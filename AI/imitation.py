import random
import pygame
import torch
import torch.nn as nn

import Globals as gp
from AI.encoding import encode_critic_extra, encode_state
from AI.reward import board_metrics, compute_reward
from Primitives.GameActions import Action
from Tetrominos import Tetrominos


def _score_board(binary_grid: list[list[int]], cleared_lines: int, landing_height: float) -> float:
    """Heuristic board score used ONLY by the one-time DAgger warm-start teacher."""
    rows = len(binary_grid)
    cols = len(binary_grid[0])
    heights = [0] * cols
    holes = 0
    hole_depth = 0
    col_transitions = 0

    for c in range(cols):
        found_block = False
        blocks_above = 0
        prev_filled = 0
        for r in range(rows):
            filled = binary_grid[r][c]
            if filled:
                if not found_block:
                    heights[c] = rows - r
                    found_block = True
                blocks_above += 1
            elif found_block:
                holes += 1
                hole_depth += blocks_above
            if filled != prev_filled:
                col_transitions += 1
            prev_filled = filled
        if not prev_filled:
            col_transitions += 1

    max_height = max(heights)
    agg_height = sum(heights)
    sq_height = sum(h * h for h in heights)
    bumpiness = sum(abs(heights[c] - heights[c + 1]) for c in range(cols - 1))

    half = cols // 2
    lr_imbalance = abs(sum(heights[:half]) - sum(heights[half:])) / half
    mean_h = agg_height / cols
    height_dev = sum(abs(h - mean_h) for h in heights)

    row_transitions = 0
    row_fill = 0.0
    if max_height > 0:
        for r in range(rows - max_height, rows):
            row = binary_grid[r]
            prev_filled = 1
            row_count = 0
            for c in range(cols):
                filled = row[c]
                if filled:
                    row_count += 1
                if filled != prev_filled:
                    row_transitions += 1
                prev_filled = filled
            if not prev_filled:
                row_transitions += 1
            if row_count > 0:
                ratio = row_count / cols
                row_fill += (ratio * ratio) * (0.5 + r / rows)

    wells = 0
    for c in range(cols):
        left_h = heights[c - 1] if c > 0 else rows
        right_h = heights[c + 1] if c < cols - 1 else rows
        depth = min(left_h, right_h) - heights[c]
        if depth > 1:
            wells += depth * (depth + 1) // 2

    return (
        (cleared_lines / 4.0) * 5.0
        + ((cleared_lines * cleared_lines) / 16.0) * 4.5
        + row_fill * 1.2
        - (holes / 40.0) * 14.0
        - (hole_depth / 100.0) * 6.0
        - (agg_height / 200.0) * 4.0
        - (max_height / 24.0) * 3.0
        - (sq_height / 4000.0) * 8.0
        - (bumpiness / 40.0) * 2.5
        - (row_transitions / 60.0) * 2.5
        - (col_transitions / 60.0) * 4.5
        - (wells / 40.0) * 3.0
        - (lr_imbalance / 10.0) * 1.5
        - (height_dev / 60.0) * 4.0
        - (landing_height / 24.0) * 3.0
    )


def _best_target_for_piece(
    placed_blocks,
    base_binary: list[list[int]],
    shape: str,
    use_hold: bool,
    initial_rotation: int = 0,
    start_pivot: tuple[int, int] | None = None,
) -> tuple[float, dict] | None:
    rows = len(placed_blocks)
    cols = len(placed_blocks[0])
    num_rots = 1 if shape == "O" else 4
    seen_landings: set[frozenset[tuple[int, int]]] = set()
    best_score = float("-inf")
    best_target = None
    pivot_origin = list(start_pivot) if start_pivot is not None else gp.SPAWN_LOCATION

    for rot_steps in range(num_rots):
        sim = Tetrominos(pivot_origin, shape, 1)
        for _ in range(initial_rotation):
            sim.SRS_rotate(True, 1, placed_blocks, 0)

        rot_ok = True
        for _ in range(rot_steps):
            before = [(int(b.map_pos[0]), int(b.map_pos[1])) for b in sim.blocks]
            sim.SRS_rotate(True, 1, placed_blocks, 0)
            after = [(int(b.map_pos[0]), int(b.map_pos[1])) for b in sim.blocks]
            if after == before:
                rot_ok = False
                break
        if rot_steps > 0 and not rot_ok:
            continue

        base_cells = [(int(b.map_pos[0]), int(b.map_pos[1])) for b in sim.blocks]
        if any(not (0 <= x < cols and 0 <= y < rows) or base_binary[y][x] for x, y in base_cells):
            continue

        reachable_dxs = [0]
        for step_dir in (-1, 1):
            dx = step_dir
            while True:
                shifted = [(x + dx, y) for x, y in base_cells]
                if any(not (0 <= x < cols and 0 <= y < rows) or base_binary[y][x] for x, y in shifted):
                    break
                reachable_dxs.append(dx)
                dx += step_dir

        for dx in reachable_dxs:
            shifted = [(x + dx, y) for x, y in base_cells]
            dy = 0
            while True:
                if any(y + dy + 1 >= rows or base_binary[y + dy + 1][x] for x, y in shifted):
                    break
                dy += 1
            landed = frozenset((x, y + dy) for x, y in shifted)
            if landed in seen_landings:
                continue
            seen_landings.add(landed)

            grid = [r[:] for r in base_binary]
            for x, y in landed:
                grid[y][x] = 1

            landing_height = rows - (sum(y for _, y in landed) / 4.0)
            kept_rows = [r for r in grid if not all(r)]
            cleared = rows - len(kept_rows)
            if cleared > 0:
                grid = [[0] * cols for _ in range(cleared)] + kept_rows

            score = _score_board(grid, cleared, landing_height)
            if score > best_score:
                best_score = score
                best_target = {
                    "use_hold": use_hold,
                    "target_rot": (initial_rotation + rot_steps) % 4,
                    "target_pivot_x": int(sim.pivot[0]) + dx,
                }

    return (best_score, best_target) if best_target is not None else None


def _pick_teacher_target(state: dict, allow_hold: bool = True) -> dict | None:
    placed_blocks = state["placed_blocks"]
    piece = state["current_piece"]
    base_binary = [[1 if cell is not None else 0 for cell in row] for row in placed_blocks]
    cur_pivot = (int(piece.pivot[0]), int(piece.pivot[1]))

    best = _best_target_for_piece(
        placed_blocks, base_binary, piece.shape, False, piece.rotation_index, start_pivot=cur_pivot
    )

    if allow_hold:
        held = state.get("held_piece")
        switch_available = state.get("switch_available", False)
        next_shapes = state.get("next_shapes", [])
        alt = None
        if held is None and next_shapes and next_shapes[0] != piece.shape:
            alt = _best_target_for_piece(placed_blocks, base_binary, next_shapes[0], True, 0)
        elif held is not None and switch_available:
            if held.shape != piece.shape or held.rotation_index != piece.rotation_index:
                alt = _best_target_for_piece(placed_blocks, base_binary, held.shape, True, held.rotation_index)
        if alt is not None and (best is None or alt[0] > best[0]):
            best = alt

    return best[1] if best is not None else None


def _teacher_next_button(state: dict, target: dict) -> Action:
    """Closed-loop button choice from the piece's actual current rotation and x position."""
    if target["use_hold"]:
        return Action.HOLD

    piece = state["current_piece"]
    rot_diff = (target["target_rot"] - (piece.rotation_index % 4)) % 4
    if rot_diff == 1:
        return Action.ROTATE_CW
    if rot_diff == 2:
        return Action.ROTATE_180
    if rot_diff == 3:
        return Action.ROTATE_CCW

    cur_x = int(piece.pivot[0])
    target_x = target["target_pivot_x"]
    if cur_x < target_x:
        return Action.RIGHT
    if cur_x > target_x:
        return Action.LEFT

    return Action.HARD_DROP


def _collect_dagger_round(game, agent, target_steps: int, beta: float, gamma: float):
    """Collect one DAgger round: with prob beta execute teacher, else execute CNN Actor's own policy.
    Every visited state is labeled with the teacher's exact corrective button.
    """
    boards = []
    metas = []
    extras = []
    actions = []
    returns = []

    ep_rewards = []
    round_lines = 0
    round_pieces = 0

    game.reset_game()
    game.init_queue()
    game.current_time = 0
    state = game.update(fixed_dt=1.0 / 60.0, headless=True, training=True)
    prev_metrics = board_metrics(state["placed_blocks"])

    def flush_episode_returns():
        g = 0.0
        ep_ret = [0.0] * len(ep_rewards)
        for i in reversed(range(len(ep_rewards))):
            g = ep_rewards[i] + gamma * g
            ep_ret[i] = g
        returns.extend(ep_ret)
        ep_rewards.clear()

    active_piece_id = None
    target = None
    piece_steps = 0

    while len(actions) < target_steps:
        pygame.event.pump()
        piece = state["current_piece"]

        # Recompute target on new piece OR if the CNN wandered off/blocked so teacher corrects from current pose
        if id(piece) != active_piece_id or target is None:
            active_piece_id = id(piece)
            piece_steps = 0
            target = _pick_teacher_target(state, allow_hold=True)
            if target is None:
                flush_episode_returns()
                game.reset_game()
                game.init_queue()
                game.current_time = 0
                state = game.update(fixed_dt=1.0 / 60.0, headless=True, training=True)
                prev_metrics = board_metrics(state["placed_blocks"])
                active_piece_id = None
                continue
            if target["use_hold"]:
                active_piece_id = None

        teacher_btn = _teacher_next_button(state, target)
        if piece_steps > 18:
            teacher_btn = Action.HARD_DROP

        b, m = encode_state(state)
        e = encode_critic_extra(state["placed_blocks"], prev_metrics)
        boards.append(b)
        metas.append(m)
        extras.append(e)
        actions.append(int(teacher_btn))

        # DAgger mixing: teacher acts with probability beta, CNN Actor drives with probability (1 - beta)
        if random.random() < beta:
            exec_btn = teacher_btn
        else:
            a, _, _ = agent.choose_action(b, m, e)
            exec_btn = Action(a)
            # If CNN wandered off the teacher's plan, let teacher re-plan from the new pose on next step
            if exec_btn != teacher_btn and exec_btn != Action.HARD_DROP:
                target = None

        prev_pose = (id(piece), int(piece.pivot[0]), int(piece.pivot[1]), piece.rotation_index)
        game.apply_actions([exec_btn], headless=True, instant_move=True)
        state = game.update(fixed_dt=1.0 / 60.0, headless=True, training=True)

        cur_piece = state["current_piece"]
        cur_pose = (id(cur_piece), int(cur_piece.pivot[0]), int(cur_piece.pivot[1]), cur_piece.rotation_index)
        state["blocked_action"] = (
            exec_btn in (Action.LEFT, Action.RIGHT, Action.ROTATE_CW, Action.ROTATE_CCW, Action.ROTATE_180, Action.HOLD)
            and cur_pose == prev_pose
        )

        reward, prev_metrics = compute_reward(state, prev_metrics)
        round_lines += state["cleared_lines"]
        if state["piece_placed"]:
            round_pieces += 1
        ep_rewards.append(reward)
        piece_steps += 1

        if state["done"]:
            flush_episode_returns()
            game.reset_game()
            game.init_queue()
            game.current_time = 0
            state = game.update(fixed_dt=1.0 / 60.0, headless=True, training=True)
            prev_metrics = board_metrics(state["placed_blocks"])
            active_piece_id = None
            target = None

    if ep_rewards:
        flush_episode_returns()

    game.reset_game()
    game.init_queue()
    game.current_time = 0

    return (
        torch.stack(boards),
        torch.stack(metas),
        torch.stack(extras),
        torch.tensor(actions, dtype=torch.long),
        torch.tensor(returns, dtype=torch.float32),
        round_pieces,
        round_lines,
    )


def _compute_class_weights(actions: torch.Tensor, num_actions: int, device) -> torch.Tensor:
    """Inverse-sqrt weights that boost HARD_DROP/HOLD without over-boosting the 3 rotation buttons."""
    counts = torch.bincount(actions, minlength=num_actions).float()
    weights = torch.ones(num_actions, dtype=torch.float32)
    present = counts > 0
    if present.any():
        inv_sqrt = torch.zeros(num_actions, dtype=torch.float32)
        inv_sqrt[present] = counts[present].rsqrt()
        inv_sqrt[present] = inv_sqrt[present] / inv_sqrt[present].mean()
        weights[present] = inv_sqrt[present].clamp(0.6, 2.0)
    # Keep rotation buttons at <= 1.0 so 3 separate spin classes don't drown out steering/dropping
    for rot_act in (Action.ROTATE_CW, Action.ROTATE_CCW, Action.ROTATE_180):
        weights[int(rot_act)] = min(float(weights[int(rot_act)]), 1.0)
    return weights.to(device)


def _train_bc_epochs(agent, actor_opt, critic_opt, boards, metas, extras, actions, returns, epochs: int, batch_size: int):
    class_weights = _compute_class_weights(actions, len(Action), agent.device)
    boards_d = agent._to_device(boards)
    metas_d = agent._to_device(metas)
    extras_d = agent._to_device(extras)
    actions_d = agent._to_device(actions)
    returns_d = agent._to_device(returns)

    agent.actor.train()
    agent.critic.train()

    n = len(actions_d)
    acc = 0.0
    ce_avg = 0.0
    vf_avg = 0.0
    for _ in range(epochs):
        pygame.event.pump()
        perm = torch.randperm(n, device=agent.device)
        total_ce = 0.0
        total_vf = 0.0
        correct = 0
        batches = 0

        for start in range(0, n, batch_size):
            idx = perm[start : start + batch_size]

            logits = agent.actor(boards_d[idx], metas_d[idx])
            ce_loss = nn.functional.cross_entropy(
                logits, actions_d[idx], weight=class_weights, label_smoothing=0.05
            )
            actor_opt.zero_grad(set_to_none=True)
            ce_loss.backward()
            nn.utils.clip_grad_norm_(agent.actor.parameters(), 1.0)
            actor_opt.step()

            vals = agent.critic(boards_d[idx], metas_d[idx], extras_d[idx]).squeeze(-1)
            vf_loss = nn.functional.mse_loss(vals, returns_d[idx])
            critic_opt.zero_grad(set_to_none=True)
            vf_loss.backward()
            nn.utils.clip_grad_norm_(agent.critic.parameters(), 1.0)
            critic_opt.step()

            total_ce += ce_loss.item()
            total_vf += vf_loss.item()
            correct += int((logits.argmax(dim=1) == actions_d[idx]).sum().item())
            batches += 1

        ce_avg = total_ce / max(1, batches)
        vf_avg = total_vf / max(1, batches)
        acc = 100.0 * correct / n

    return ce_avg, acc, vf_avg


def warm_start_agent(
    agent,
    game,
    steps_per_round: int = 3000,
    betas: tuple[float, ...] = (1.0, 0.5, 0.25, 0.10),
    epochs_per_round: int = 4,
    batch_size: int | None = None,
    lr: float = 1e-3,
):
    """Iterative DAgger warm-start: trains CNN on its own visited states + teacher corrections, then snapshots KL anchor."""
    if batch_size is None:
        batch_size = 256 if agent.device.type == "cuda" else 128
    print(f"[DAgger Warm-Start] Running {len(betas)} rounds x {steps_per_round} steps on {agent.device} (bs={batch_size})...")
    actor_opt = torch.optim.Adam(agent.actor.parameters(), lr=lr, weight_decay=1e-4)
    critic_opt = torch.optim.Adam(agent.critic.parameters(), lr=lr, weight_decay=1e-4)

    all_boards, all_metas, all_extras, all_actions, all_returns = [], [], [], [], []

    for r_idx, beta in enumerate(betas, start=1):
        b, m, e, a, ret, pieces, lines = _collect_dagger_round(game, agent, steps_per_round, beta, agent.gamma)
        all_boards.append(b)
        all_metas.append(m)
        all_extras.append(e)
        all_actions.append(a)
        all_returns.append(ret)

        agg_b = torch.cat(all_boards, dim=0)
        agg_m = torch.cat(all_metas, dim=0)
        agg_e = torch.cat(all_extras, dim=0)
        agg_a = torch.cat(all_actions, dim=0)
        agg_r = torch.cat(all_returns, dim=0)

        ce, acc, vf = _train_bc_epochs(
            agent, actor_opt, critic_opt, agg_b, agg_m, agg_e, agg_a, agg_r, epochs_per_round, batch_size
        )
        print(
            f"  DAgger Round {r_idx}/{len(betas)} (beta={beta:.2f}) | Data: {len(agg_a)} "
            f"| RoundPieces: {pieces} Lines: {lines} | CE: {ce:.3f} Acc: {acc:.1f}% CriticMSE: {vf:.2f}"
        )

    # Freeze a reference copy of the warm-started Actor as PPO's KL anchor
    agent.snapshot_reference_policy()
    agent.save_models()
    print("[DAgger Warm-Start] Done & saved (with frozen KL reference anchor). Handing over to pure PPO!")
