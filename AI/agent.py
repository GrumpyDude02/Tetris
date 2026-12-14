import os
import torch
import torch.nn as nn
from torch.distributions import Categorical

from AI.actor import Actor
from AI.critic import Critic
from AI.encoding import CAND_META_DIM, STATE_META_DIM


def _try_directml():
    try:
        import torch_directml

        if torch_directml.is_available():
            return torch_directml
    except ImportError:
        pass
    return None


def select_device(preferred: str | None = None) -> torch.device:
    """Pick CUDA > MPS > DirectML (Intel Iris Xe / AMD) > CPU."""
    dml_mod = None
    if preferred is not None:
        if preferred.lower() in ("dml", "directml"):
            dml_mod = _try_directml()
            if dml_mod is None:
                raise RuntimeError("DirectML requested, but torch-directml is not available.")
            device = dml_mod.device()
        else:
            device = torch.device(preferred)
    elif torch.cuda.is_available():
        device = torch.device("cuda")
    elif getattr(torch.backends, "mps", None) is not None and torch.backends.mps.is_available():
        device = torch.device("mps")
    else:
        dml_mod = _try_directml()
        if dml_mod is not None:
            device = dml_mod.device()
        else:
            device = torch.device("cpu")

    if device.type == "cuda":
        torch.backends.cudnn.benchmark = True
        torch.backends.cuda.matmul.allow_tf32 = True
        torch.backends.cudnn.allow_tf32 = True
        if hasattr(torch, "set_float32_matmul_precision"):
            torch.set_float32_matmul_precision("high")
        gpu_name = torch.cuda.get_device_name(device)
        print(f"[Device] Using CUDA GPU: {gpu_name} (CUDA {torch.version.cuda})")
    elif device.type == "mps":
        print("[Device] Using Apple Metal GPU (MPS)")
    elif device.type == "privateuseone":
        dml_mod = dml_mod or _try_directml()
        gpu_name = dml_mod.device_name(0) if dml_mod is not None else "DirectML GPU"
        print(f"[Device] Using DirectML GPU: {gpu_name}")
    else:
        print("[Device] Using CPU")

    return device


def _state_dict_to_cpu(obj):
    """Recursively move tensors in an optimizer state_dict to CPU for cross-device checkpoint portability."""
    if isinstance(obj, torch.Tensor):
        return obj.detach().cpu()
    if isinstance(obj, dict):
        return {k: _state_dict_to_cpu(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_state_dict_to_cpu(v) for v in obj]
    if isinstance(obj, tuple):
        return tuple(_state_dict_to_cpu(v) for v in obj)
    return obj


class _DirectMLAdam(torch.optim.Optimizer):
    """Exact Adam using mul_/add_ instead of lerp_ so DirectML (Iris Xe) stays 100% on GPU with no CPU fallback."""

    def __init__(self, params, lr: float = 3e-4, betas=(0.9, 0.999), eps: float = 1e-5):
        super().__init__(params, dict(lr=lr, betas=betas, eps=eps))

    @torch.no_grad()
    def step(self, closure=None):
        loss = None
        if closure is not None:
            with torch.enable_grad():
                loss = closure()
        for group in self.param_groups:
            lr = group["lr"]
            beta1, beta2 = group["betas"]
            eps = group["eps"]
            for p in group["params"]:
                if p.grad is None:
                    continue
                grad = p.grad
                state = self.state[p]
                if len(state) == 0:
                    state["step"] = 0
                    state["exp_avg"] = torch.zeros_like(p)
                    state["exp_avg_sq"] = torch.zeros_like(p)
                step_val = int(state["step"].item()) if isinstance(state["step"], torch.Tensor) else int(state["step"])
                step_val += 1
                state["step"] = step_val
                exp_avg = state["exp_avg"]
                exp_avg_sq = state["exp_avg_sq"]

                exp_avg.mul_(beta1).add_(grad, alpha=1.0 - beta1)
                exp_avg_sq.mul_(beta2).addcmul_(grad, grad, value=1.0 - beta2)

                bias_c1 = 1.0 - beta1 ** step_val
                bias_c2 = 1.0 - beta2 ** step_val
                step_size = lr / bias_c1
                denom = (exp_avg_sq.sqrt() / (bias_c2 ** 0.5)).add_(eps)
                p.addcdiv_(exp_avg, denom, value=-step_size)
        return loss


def _dml_bucket_size(n: int) -> int:
    """Round batch size to fixed buckets so DirectML caches DX12 shaders with minimal padding waste."""
    if n <= 64:
        return 64
    if n <= 128:
        return 128
    if n <= 256:
        return 256
    if n <= 512:
        return 512
    return ((n + 255) // 256) * 256


def _masked_log_probs_and_entropy(
    padded_logits: torch.Tensor,
    valid_mask: torch.Tensor,
    chosen_idx: torch.Tensor,
) -> tuple[torch.Tensor, torch.Tensor]:
    """NaN-safe Categorical log_prob and entropy over variable-length candidate sets."""
    masked_logits = padded_logits.masked_fill(~valid_mask, -1e9)
    log_probs_all = torch.log_softmax(masked_logits, dim=-1)
    probs_all = torch.softmax(masked_logits, dim=-1)
    chosen_log_probs = log_probs_all.gather(1, chosen_idx.unsqueeze(1)).squeeze(1)
    entropy = -(probs_all * log_probs_all).masked_fill(~valid_mask, 0.0).sum(dim=-1).mean()
    return chosen_log_probs, entropy


class BatchManager:
    """Stores variable-sized candidate afterstate transitions (1 entry = 1 piece placement)."""

    def __init__(self, batch_size: int):
        self.batch_size = batch_size
        self.clear()

    def clear(self):
        self.state_boards: list[torch.Tensor] = []
        self.state_metas: list[torch.Tensor] = []
        self.cand_boards: list[torch.Tensor] = []
        self.cand_metas: list[torch.Tensor] = []
        self.actions: list[int] = []
        self.probas: list[float] = []
        self.rewards: list[float] = []
        self.values: list[float] = []
        self.dones: list[float] = []

    def add_entry(
        self,
        state_board: torch.Tensor,
        state_meta: torch.Tensor,
        cand_boards: torch.Tensor,
        cand_metas: torch.Tensor,
        action: int,
        proba: float,
        reward: float,
        value: float,
        done: float,
    ):
        self.state_boards.append(state_board)
        self.state_metas.append(state_meta)
        self.cand_boards.append(cand_boards)
        self.cand_metas.append(cand_metas)
        self.actions.append(action)
        self.probas.append(proba)
        self.rewards.append(reward)
        self.values.append(value)
        self.dones.append(done)


class Agent:
    """Afterstate CNN-PPO Agent: scores all BFS-reachable final placements and samples via PPO."""

    def __init__(
        self,
        board_shape: tuple[int, int, int],
        cand_meta_dim: int = CAND_META_DIM,
        state_meta_dim: int = STATE_META_DIM,
        batch_size: int | None = None,
        steps: int | None = None,
        gamma: float = 0.99,
        lamb: float = 0.95,
        actor_lr: float = 3e-4,
        critic_lr: float = 3e-4,
        epoch: int = 3,
        l_clip: float = 0.2,
        c1: float = 0.5,
        c2: float = 0.01,
        target_kl: float = 0.02,
        chkpt_path: str = "ppo",
        device: str | None = None,
    ):
        self.device = select_device(device)
        self._is_cuda = self.device.type == "cuda"
        self._is_dml = self.device.type == "privateuseone"

        # 1 step = 1 placed piece (~40-80 candidate boards each)
        if steps is None:
            steps = 1024 if self._is_cuda else 512
        if batch_size is None:
            batch_size = 64 if self._is_cuda else 32

        # Hyperparameters
        self.steps = steps
        self.gamma = gamma
        self.lamb = lamb
        self.epoch = epoch
        self.l_clip = l_clip
        self.c1 = c1
        self.c2 = c2
        self.actor_lr = actor_lr
        self.critic_lr = critic_lr
        self.target_kl = target_kl
        self.fit_calls = 0

        # Networks & Optimizers
        self.chkpt_dir = chkpt_path
        self.actor = Actor(board_shape, meta_dim=cand_meta_dim, chkpt_path=chkpt_path).to(self.device)
        self.critic = Critic(board_shape, meta_dim=state_meta_dim, chkpt_path=chkpt_path).to(self.device)
        if self._is_dml:
            self.actor_opt = _DirectMLAdam(self.actor.parameters(), lr=actor_lr, eps=1e-5)
            self.critic_opt = _DirectMLAdam(self.critic.parameters(), lr=critic_lr, eps=1e-5)
        else:
            self.actor_opt = torch.optim.Adam(self.actor.parameters(), lr=actor_lr, eps=1e-5)
            self.critic_opt = torch.optim.Adam(self.critic.parameters(), lr=critic_lr, eps=1e-5)

        # Rollout buffer
        self.memory = BatchManager(batch_size)

    def _to_device(self, tensor: torch.Tensor) -> torch.Tensor:
        if self._is_cuda and tensor.device.type == "cpu":
            return tensor.pin_memory().to(self.device, non_blocking=True)
        return tensor.to(self.device)

    def _actor_forward(self, boards: torch.Tensor, metas: torch.Tensor) -> torch.Tensor:
        """Run Actor CNN; on DirectML, pad to fixed batch buckets to avoid DX12 shader recompiles."""
        n = boards.shape[0]
        if not self._is_dml:
            return self.actor(self._to_device(boards), self._to_device(metas)).squeeze(-1)

        bucket = _dml_bucket_size(n)
        if bucket == n:
            return self.actor(boards.float().to(self.device), metas.to(self.device)).squeeze(-1)

        pad_b = torch.zeros((bucket,) + boards.shape[1:], dtype=torch.float32)
        pad_b[:n] = boards.float()
        pad_m = torch.zeros((bucket,) + metas.shape[1:], dtype=metas.dtype)
        pad_m[:n] = metas
        out = self.actor(pad_b.to(self.device), pad_m.to(self.device)).squeeze(-1)
        return out[:n]

    @property
    def current_actor_lr(self) -> float:
        return float(self.actor_opt.param_groups[0]["lr"])

    def has_checkpoint(self) -> bool:
        return os.path.exists(self.actor.chkpt_path) and os.path.exists(self.critic.chkpt_path)

    def save_models(self):
        self.actor.save_checkpoint()
        self.critic.save_checkpoint()
        opt_path = os.path.join(self.chkpt_dir, "optimizers.pt")
        torch.save(
            {
                "actor_opt": _state_dict_to_cpu(self.actor_opt.state_dict()),
                "critic_opt": _state_dict_to_cpu(self.critic_opt.state_dict()),
                "fit_calls": self.fit_calls,
            },
            opt_path,
        )

    def load_models(self) -> bool:
        if not self.has_checkpoint():
            return False
        try:
            self.actor.load_checkpoint(self.device)
            self.critic.load_checkpoint(self.device)
            opt_path = os.path.join(self.chkpt_dir, "optimizers.pt")
            if os.path.exists(opt_path):
                try:
                    opt_state = torch.load(opt_path, map_location="cpu", weights_only=True)
                    self.actor_opt.load_state_dict(opt_state["actor_opt"])
                    self.critic_opt.load_state_dict(opt_state["critic_opt"])
                    for pg in self.actor_opt.param_groups:
                        pg["lr"] = self.actor_lr
                    for pg in self.critic_opt.param_groups:
                        pg["lr"] = self.critic_lr
                    self.fit_calls = opt_state.get("fit_calls", 0)
                except Exception:
                    pass
            return True
        except RuntimeError as e:
            print(f"Skipping incompatible checkpoint ({e})")
            return False

    def choose_placement(
        self,
        cand_boards: torch.Tensor,
        cand_metas: torch.Tensor,
        state_board: torch.Tensor,
        state_meta: torch.Tensor,
        greedy: bool = False,
    ) -> tuple[int, float, float]:
        """Score all K reachable afterstates in one batched pass; argmax if greedy else sample."""
        self.actor.eval()
        with torch.no_grad():
            logits = self._actor_forward(cand_boards, cand_metas).cpu()
            if greedy:
                return int(logits.argmax().item()), 0.0, 0.0

            sb = state_board.unsqueeze(0).float().to(self.device) if self._is_dml else self._to_device(state_board.unsqueeze(0))
            sm = self._to_device(state_meta.unsqueeze(0))
            self.critic.eval()
            dist = Categorical(logits=logits)
            action = dist.sample()
            log_prob = dist.log_prob(action)
            value = self.critic(sb, sm).cpu()

        return int(action.item()), float(log_prob.item()), float(value.item())

    def remember(
        self,
        state_board: torch.Tensor,
        state_meta: torch.Tensor,
        cand_boards: torch.Tensor,
        cand_metas: torch.Tensor,
        action: int,
        log_prob: float,
        reward: float,
        value: float,
        done: float,
    ):
        self.memory.add_entry(
            state_board, state_meta, cand_boards, cand_metas, action, log_prob, reward, value, done
        )

    def fit(self, next_state_board: torch.Tensor, next_state_meta: torch.Tensor):
        n = len(self.memory.actions)
        if n == 0:
            return

        self.actor.train()
        self.critic.train()

        # 1. Bootstrap value V_T for the state right after the rollout ended
        with torch.no_grad():
            nsb = (
                next_state_board.unsqueeze(0).float().to(self.device)
                if self._is_dml
                else self._to_device(next_state_board.unsqueeze(0))
            )
            next_value = self.critic(
                nsb,
                self._to_device(next_state_meta.unsqueeze(0)),
            ).squeeze().cpu().item()

        # 2. Compute GAE Advantages & Returns on CPU (avoids n tiny GPU sync kernels)
        rewards_cpu = torch.tensor(self.memory.rewards, dtype=torch.float32)
        values_cpu = torch.tensor(self.memory.values, dtype=torch.float32)
        dones_cpu = torch.tensor(self.memory.dones, dtype=torch.float32)

        advantages_cpu = torch.zeros(n, dtype=torch.float32)
        gae = 0.0
        for t in reversed(range(n)):
            next_non_terminal = 1.0 - float(dones_cpu[t])
            next_val = next_value if t == n - 1 else float(values_cpu[t + 1])
            delta = float(rewards_cpu[t]) + self.gamma * next_val * next_non_terminal - float(values_cpu[t])
            gae = delta + self.gamma * self.lamb * next_non_terminal * gae
            advantages_cpu[t] = gae

        returns_cpu = advantages_cpu + values_cpu
        advantages_cpu = (advantages_cpu - advantages_cpu.mean()) / (advantages_cpu.std(unbiased=False) + 1e-8)

        # 3. Transfer rollout tensors to target device
        sb_stack = torch.stack(self.memory.state_boards)
        state_boards = sb_stack.float().to(self.device) if self._is_dml else self._to_device(sb_stack)
        state_metas = self._to_device(torch.stack(self.memory.state_metas))
        actions = self._to_device(torch.tensor(self.memory.actions, dtype=torch.long))
        old_log_probs = self._to_device(torch.tensor(self.memory.probas, dtype=torch.float32))
        returns = self._to_device(returns_cpu)
        advantages = self._to_device(advantages_cpu)

        # 4. PPO Epochs & Mini-Batch Updates over variable-length candidate sets
        kl_exceeded = False
        batch_size = self.memory.batch_size
        cand_boards_list = self.memory.cand_boards
        cand_metas_list = self.memory.cand_metas

        for _ in range(self.epoch):
            perm = torch.randperm(n).tolist()

            for start in range(0, n, batch_size):
                mb_list = perm[start : start + batch_size]
                mb_idx = self._to_device(torch.tensor(mb_list, dtype=torch.long))
                b_len = len(mb_list)

                # Critic update on pre-placement states
                new_values = self.critic(state_boards[mb_idx], state_metas[mb_idx]).squeeze(-1)
                critic_loss = self.c1 * nn.functional.mse_loss(new_values, returns[mb_idx])

                self.critic_opt.zero_grad(set_to_none=True)
                critic_loss.backward()
                nn.utils.clip_grad_norm_(self.critic.parameters(), 0.5)
                self.critic_opt.step()

                # Actor update: pack all candidate boards in this mini-batch into 1 flat CNN pass
                if not kl_exceeded:
                    mb_cb = [cand_boards_list[i] for i in mb_list]
                    mb_cm = [cand_metas_list[i] for i in mb_list]
                    counts = [t.shape[0] for t in mb_cb]
                    max_k = max(counts)

                    flat_cb_cpu = torch.cat(mb_cb, dim=0)
                    flat_cm_cpu = torch.cat(mb_cm, dim=0)
                    flat_logits = self._actor_forward(flat_cb_cpu, flat_cm_cpu)

                    # Build scatter indices on CPU then transfer (avoids repeat_interleave issues on DirectML)
                    row_ids = self._to_device(
                        torch.repeat_interleave(torch.arange(b_len), torch.tensor(counts, dtype=torch.long))
                    )
                    col_ids = self._to_device(torch.cat([torch.arange(k) for k in counts], dim=0))
                    padded_logits = torch.zeros((b_len, max_k), dtype=flat_logits.dtype, device=self.device)
                    valid_mask = torch.zeros((b_len, max_k), dtype=torch.bool, device=self.device)
                    padded_logits[row_ids, col_ids] = flat_logits
                    valid_mask[row_ids, col_ids] = True

                    new_log_probs, entropy = _masked_log_probs_and_entropy(
                        padded_logits, valid_mask, actions[mb_idx]
                    )

                    log_ratio = new_log_probs - old_log_probs[mb_idx]
                    ratio = log_ratio.exp()

                    with torch.no_grad():
                        approx_kl = ((ratio - 1.0) - log_ratio).mean().item()
                    if self.target_kl is not None and approx_kl > self.target_kl:
                        kl_exceeded = True
                        continue

                    surr1 = ratio * advantages[mb_idx]
                    surr2 = torch.clamp(ratio, 1.0 - self.l_clip, 1.0 + self.l_clip) * advantages[mb_idx]
                    actor_loss = -torch.min(surr1, surr2).mean() - self.c2 * entropy

                    self.actor_opt.zero_grad(set_to_none=True)
                    actor_loss.backward()
                    nn.utils.clip_grad_norm_(self.actor.parameters(), 0.5)
                    self.actor_opt.step()

        self.fit_calls += 1
        self.memory.clear()
