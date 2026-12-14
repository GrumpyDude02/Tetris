# Super-linear rewards for 0, 1, 2, 3, 4 lines cleared simultaneously
LINE_CLEAR_REWARDS = (0.0, 3.0, 7.0, 13.0, 22.0)

# Style bonuses for real tricks (only paid when clearing lines or plugging an existing hole — never farmable)
T_SPIN_CLEAR_BONUS = (0.0, 4.0, 9.0, 15.0, 15.0)   # T-Spin Single=7, Double=16, Triple=28
SPIN_TUCK_CLEAR_BONUS = 2.5                        # Extra per cleared line on S/Z/J/L/I spins & overhang tucks
TUCK_HOLE_FILL_BONUS = 0.80                        # Tucking/spinning into a cavity that reduces total holes

# Positive per-piece survival reward (safe in placement mode: every step locks a piece, so no stalling!)
# Keeps expected future value positive on messy boards so the agent fights to dig out instead of suiciding.
SURVIVAL_BONUS = 0.35
CLEAN_PLACEMENT_BONUS = 0.15
GAME_OVER_PENALTY = 15.0

# 7 orthogonal board-potential weights:
# Strong quadratic height (W_SQ_HEIGHT) crushes vertical towers while moderate bumpiness/dev
# still allows low T-spin cavities & Tetris wells.
W_HOLES = 0.45
W_HOLE_DEPTH = 0.06
W_SQ_HEIGHT = 0.014
W_BUMPINESS = 0.07
W_HEIGHT_DEV = 0.08
W_ROW_TRANSITIONS = 0.04
W_ROW_FILL = 0.80


def board_metrics(placed_blocks) -> tuple[int, int, int, int, float, int, float, int]:
    """Compute 7 orthogonal structural board metrics (+ filled_cells) in one fast pass."""
    rows = len(placed_blocks)
    cols = len(placed_blocks[0])
    heights = [0] * cols
    holes = 0
    hole_depth = 0
    filled_cells = 0

    for c in range(cols):
        found_block = False
        blocks_above = 0
        for r in range(rows):
            if placed_blocks[r][c] is not None:
                filled_cells += 1
                if not found_block:
                    heights[c] = rows - r
                    found_block = True
                blocks_above += 1
            elif found_block:
                holes += 1
                hole_depth += blocks_above

    max_height = max(heights)
    sq_height = sum(h * h for h in heights)
    bumpiness = sum(abs(heights[c] - heights[c + 1]) for c in range(cols - 1))

    mean_h = sum(heights) / cols
    height_dev = sum(abs(h - mean_h) for h in heights)

    # Row transitions & smoothly bottom-weighted quadratic row-fill progress across all occupied rows
    row_transitions = 0
    row_fill = 0.0
    if max_height > 0:
        for r in range(rows - max_height, rows):
            row = placed_blocks[r]
            prev_filled = True
            row_count = 0
            for c in range(cols):
                filled = row[c] is not None
                if filled:
                    row_count += 1
                if filled != prev_filled:
                    row_transitions += 1
                prev_filled = filled
            if not prev_filled:
                row_transitions += 1
            if row_count > 0:
                ratio = row_count / cols
                depth_weight = 0.25 + 0.75 * (r / rows)
                row_fill += (ratio * ratio) * depth_weight

    return (
        holes,
        hole_depth,
        sq_height,
        bumpiness,
        height_dev,
        row_transitions,
        row_fill,
        filled_cells,
    )


def board_potential(metrics: tuple[int, int, int, int, float, int, float, int]) -> float:
    """Scalar board quality score (0.0 for an empty board)."""
    (
        holes,
        hole_depth,
        sq_height,
        bumpiness,
        height_dev,
        row_transitions,
        row_fill,
        _filled_cells,
    ) = metrics
    return (
        row_fill * W_ROW_FILL
        - (
            holes * W_HOLES
            + hole_depth * W_HOLE_DEPTH
            + sq_height * W_SQ_HEIGHT
            + bumpiness * W_BUMPINESS
            + height_dev * W_HEIGHT_DEV
            + row_transitions * W_ROW_TRANSITIONS
        )
    )


def compute_reward(state: dict, prev_metrics: tuple) -> tuple[float, tuple]:
    reward = 0.0

    # 1. Explicit line-clear reward + spin/tuck trick bonuses
    cleared = state.get("cleared_lines", 0)
    is_spin = state.get("is_spin", False)
    spin_shape = state.get("spin_shape", None)
    if cleared > 0:
        c_idx = min(cleared, 4)
        reward += LINE_CLEAR_REWARDS[c_idx]
        if is_spin:
            if spin_shape == "T":
                reward += T_SPIN_CLEAR_BONUS[c_idx]
            else:
                reward += SPIN_TUCK_CLEAR_BONUS * c_idx

    # 2. Potential-based board quality shaping
    curr_metrics = board_metrics(state["placed_blocks"])
    reward += board_potential(curr_metrics) - board_potential(prev_metrics)

    # 3. Positive survival + clean-placement + hole-plugging tuck bonuses (never awarded on game over)
    if not state["done"]:
        reward += SURVIVAL_BONUS
        if curr_metrics[0] <= prev_metrics[0]:
            reward += CLEAN_PLACEMENT_BONUS
        if is_spin and curr_metrics[0] < prev_metrics[0]:
            reward += TUCK_HOLE_FILL_BONUS
    else:
        reward -= GAME_OVER_PENALTY

    return reward, curr_metrics
