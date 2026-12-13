import copy
import os
import torch
import torch.nn as nn
from torch.distributions import Categorical, kl_divergence

from AI.actor import Actor
from AI.critic import Critic
from AI.encoding import CRITIC_EXTRA_DIM


def select_device(preferred: str | None = None) -> torch.device:
    """Pick CUDA > MPS > CPU and enable fast cuDNN/TF32 kernels on NVIDIA GPUs."""
    if preferred is not None:
        device = torch.device(preferred)
    elif torch.cuda.is_available():
        device = torch.device("cuda")
    elif getattr(torch.backends, "mps", None) is not None and torch.backends.mps.is_available():
        device = torch.device("mps")
    else:
        device = torch.device("cpu")

    if device.type == "cuda":
        torch.backends.cudnn.benchmark = True
        torch.backends.cuda.matmul.allow_tf32 = True
        torch.backends.cudnn.allow_tf32 = True
        if hasattr(torch, "set_float32_matmul_precision"):
            torch.set_float32_matmul_precision("high")
        gpu_name = torch.cuda.get_device_name(device)
        print(f"[Device] Using GPU: {gpu_name} (CUDA {torch.version.cuda})")
    elif device.type == "mps":
        print("[Device] Using Apple Metal GPU (MPS)")
    else:
        print("[Device] Using CPU (for NVIDIA GPU, install CUDA PyTorch)")

    return device


class BatchManager:
    def __init__(self, batch_size: int):
        self.batch_size = batch_size
        self.clear()

    def clear(self):
        self.boards = []
        self.metas = []
        self.extras = []
        self.actions = []
        self.probas = []
        self.rewards = []
        self.values = []
        self.dones = []

    def add_entry(self, board, meta, extra, action, proba, reward, value, done):
        self.boards.append(board)
        self.metas.append(meta)
        self.extras.append(extra)
        self.actions.append(action)
        self.probas.append(proba)
        self.rewards.append(reward)
        self.values.append(value)
        self.dones.append(done)

    def get_tensors(self):
        return (
            torch.stack(self.boards),
            torch.stack(self.metas),
            torch.stack(self.extras),
            torch.tensor(self.actions, dtype=torch.long),
            torch.tensor(self.probas, dtype=torch.float32),
            torch.tensor(self.rewards, dtype=torch.float32),
            torch.tensor(self.values, dtype=torch.float32),
            torch.tensor(self.dones, dtype=torch.float32),
        )


class Agent:
    """Visual CNN button-pressing PPO Agent with GPU acceleration, Asymmetric Critic & KL Anchor."""

    def __init__(
        self,
        actions: int,
        board_shape: tuple[int, int, int],
        meta_dim: int = 74,
        extra_dim: int = CRITIC_EXTRA_DIM,
        batch_size: int | None = None,
        steps: int | None = None,
        gamma: float = 0.99,
        lamb: float = 0.95,
        actor_lr: float = 3e-5,
        critic_lr: float = 3e-4,
        epoch: int = 4,
        l_clip: float = 0.15,
        c1: float = 0.5,
        c2: float = 0.002,
        target_kl: float = 0.015,
        kl_ref_coef: float = 0.08,
        critic_warmup_updates: int = 5,
        chkpt_path: str = "ppo",
        device: str | None = None,
    ):
        self.device = select_device(device)
        self._is_cuda = self.device.type == "cuda"

        if steps is None:
            steps = 4096 if self._is_cuda else 2048
        if batch_size is None:
            batch_size = 256 if self._is_cuda else 128

        # Hyperparameters
        self.steps = steps
        self.gamma = gamma
        self.lamb = lamb
        self.epoch = epoch
        self.l_clip = l_clip
        self.c1 = c1
        self.c2 = c2
        self.target_kl = target_kl
        self.kl_ref_coef = kl_ref_coef
        self.critic_warmup_updates = critic_warmup_updates
        self.fit_calls = 0

        # Networks & Optimizers
        self.chkpt_dir = chkpt_path
        self.ref_actor_path = os.path.join(chkpt_path, "ref_actor.pt")
        self.actor = Actor(actions, board_shape, meta_dim, chkpt_path=chkpt_path).to(self.device)
        self.critic = Critic(board_shape, meta_dim, extra_dim=extra_dim, chkpt_path=chkpt_path).to(self.device)
        self.ref_actor: Actor | None = None
        self.actor_opt = torch.optim.Adam(self.actor.parameters(), lr=actor_lr, eps=1e-5)
        self.critic_opt = torch.optim.Adam(self.critic.parameters(), lr=critic_lr, eps=1e-5)

        # Rollout buffer
        self.memory = BatchManager(batch_size)

    def _to_device(self, tensor: torch.Tensor) -> torch.Tensor:
        if self._is_cuda and tensor.device.type == "cpu":
            return tensor.pin_memory().to(self.device, non_blocking=True)
        return tensor.to(self.device)

    def snapshot_reference_policy(self):
        """Freeze a copy of the current Actor as the KL anchor (prevents forgetting imitation skills)."""
        self.ref_actor = copy.deepcopy(self.actor).to(self.device)
        self.ref_actor.eval()
        for p in self.ref_actor.parameters():
            p.requires_grad = False

    def has_checkpoint(self) -> bool:
        return os.path.exists(self.actor.chkpt_path) and os.path.exists(self.critic.chkpt_path)

    def save_models(self):
        self.actor.save_checkpoint()
        self.critic.save_checkpoint()
        if self.ref_actor is not None:
            os.makedirs(os.path.dirname(self.ref_actor_path), exist_ok=True)
            torch.save(self.ref_actor.state_dict(), self.ref_actor_path)
        opt_path = os.path.join(self.chkpt_dir, "optimizers.pt")
        torch.save(
            {
                "actor_opt": self.actor_opt.state_dict(),
                "critic_opt": self.critic_opt.state_dict(),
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
            if os.path.exists(self.ref_actor_path):
                self.snapshot_reference_policy()
                self.ref_actor.load_state_dict(
                    torch.load(self.ref_actor_path, map_location=self.device, weights_only=True)
                )
            opt_path = os.path.join(self.chkpt_dir, "optimizers.pt")
            if os.path.exists(opt_path):
                opt_state = torch.load(opt_path, map_location="cpu", weights_only=True)
                self.actor_opt.load_state_dict(opt_state["actor_opt"])
                self.critic_opt.load_state_dict(opt_state["critic_opt"])
                self.fit_calls = opt_state.get("fit_calls", 0)
            return True
        except RuntimeError as e:
            print(f"Skipping incompatible checkpoint ({e})")
            return False

    def choose_action(self, board: torch.Tensor, meta: torch.Tensor, extra: torch.Tensor):
        """Phase 1: Pick a button press (pure visual Actor) and estimate V(s) (Asymmetric Critic)."""
        b = self._to_device(board.unsqueeze(0))
        m = self._to_device(meta.unsqueeze(0))
        e = self._to_device(extra.unsqueeze(0))

        self.actor.eval()
        self.critic.eval()
        with torch.no_grad():
            logits = self.actor(b, m)
            dist = Categorical(logits=logits)
            action = dist.sample()
            log_prob = dist.log_prob(action)
            value = self.critic(b, m, e)

        return int(action.item()), float(log_prob.item()), float(value.item())

    def remember(self, board, meta, extra, action, log_prob, reward, value, done):
        """Phase 1: Store one transition in BatchManager."""
        self.memory.add_entry(board, meta, extra, action, log_prob, reward, value, done)

    def fit(self, next_board: torch.Tensor, next_meta: torch.Tensor, next_extra: torch.Tensor):
        if len(self.memory.actions) == 0:
            return

        self.actor.train()
        self.critic.train()

        # 1. Bootstrap value V_T for the state right after the rollout ended
        with torch.no_grad():
            next_value = self.critic(
                self._to_device(next_board.unsqueeze(0)),
                self._to_device(next_meta.unsqueeze(0)),
                self._to_device(next_extra.unsqueeze(0)),
            ).squeeze().item()

        # 2. Fetch rollout tensors and transfer asynchronously to GPU if CUDA
        boards, metas, extras, actions, old_log_probs, rewards, values, dones = self.memory.get_tensors()
        boards = self._to_device(boards)
        metas = self._to_device(metas)
        extras = self._to_device(extras)
        actions = self._to_device(actions)
        old_log_probs = self._to_device(old_log_probs)
        rewards = self._to_device(rewards)
        values = self._to_device(values)
        dones = self._to_device(dones)

        n = len(rewards)

        # 3. Compute GAE Advantages & Returns (backward)
        advantages = torch.zeros(n, dtype=torch.float32, device=self.device)
        gae = 0.0
        for t in reversed(range(n)):
            next_non_terminal = 1.0 - dones[t]
            next_val = next_value if t == n - 1 else values[t + 1]
            delta = rewards[t] + self.gamma * next_val * next_non_terminal - values[t]
            gae = delta + self.gamma * self.lamb * next_non_terminal * gae
            advantages[t] = gae

        returns = advantages + values
        advantages = (advantages - advantages.mean()) / (advantages.std(unbiased=False) + 1e-8)

        # 4. PPO Epochs & Mini-Batch Updates
        update_actor = self.fit_calls >= self.critic_warmup_updates
        kl_exceeded = False
        batch_size = self.memory.batch_size

        for _ in range(self.epoch):
            indices = torch.randperm(n, device=self.device)

            for start in range(0, n, batch_size):
                mb_idx = indices[start : start + batch_size]

                # Critic update (always runs with Asymmetric board stats)
                new_values = self.critic(boards[mb_idx], metas[mb_idx], extras[mb_idx]).squeeze(-1)
                critic_loss = self.c1 * nn.functional.mse_loss(new_values, returns[mb_idx])

                self.critic_opt.zero_grad(set_to_none=True)
                critic_loss.backward()
                nn.utils.clip_grad_norm_(self.critic.parameters(), 0.5)
                self.critic_opt.step()

                # Actor update (protected by Critic warmup, target_kl, and frozen ref_actor KL anchor)
                if update_actor and not kl_exceeded:
                    logits = self.actor(boards[mb_idx], metas[mb_idx])
                    dist = Categorical(logits=logits)
                    new_log_probs = dist.log_prob(actions[mb_idx])
                    entropy = dist.entropy().mean()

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

                    if self.ref_actor is not None and self.kl_ref_coef > 0.0:
                        with torch.no_grad():
                            ref_dist = Categorical(logits=self.ref_actor(boards[mb_idx], metas[mb_idx]))
                        actor_loss = actor_loss + self.kl_ref_coef * kl_divergence(dist, ref_dist).mean()

                    self.actor_opt.zero_grad(set_to_none=True)
                    actor_loss.backward()
                    nn.utils.clip_grad_norm_(self.actor.parameters(), 0.5)
                    self.actor_opt.step()

        self.fit_calls += 1
        self.memory.clear()
