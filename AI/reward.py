from Primitives.GameActions import Action

# Super-linear rewards for 0, 1, 2, 3, 4 lines cleared simultaneously
LINE_CLEAR_REWARDS = (0.0, 3.0, 7.0, 13.0, 22.0)

STEP_PENALTY = 0.005
BLOCKED_ACTION_PENALTY = 0.02
REDUNDANT_SPIN_PENALTY = 0.015
NEW_COL_BONUS = 0.008
PIECE_PLACED_BONUS = 0.15
GAME_OVER_PENALTY = 10.0

# 7 orthogonal board-potential weights (well-scaled relative to line clears & game over)
W_HOLES = 0.40
W_HOLE_DEPTH = 0.06
W_SQ_HEIGHT = 0.004
W_BUMPINESS = 0.04
W_HEIGHT_DEV = 0.06
W_ROW_TRANSITIONS = 0.03
W_ROW_FILL = 0.90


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

    # Row transitions & bottom-weighted quadratic row-fill progress across occupied rows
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
            if row_count > 0 and r >= rows - 6:
                ratio = row_count / cols
                depth_weight = (r - (rows - 7)) / 6.0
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


GAMMA = 0.995

LINE_CLEAR_REWARDS = (0.0, 3.0, 7.0, 13.0, 22.0)

STEP_PENALTY = 0.005
BLOCKED_ACTION_PENALTY = 0.02
GAME_OVER_PENALTY = 10.0


def compute_reward(state, prev_metrics, gamma=GAMMA):

    reward = 0.0

    # Explicit line-clear reward
    cleared = state.get("cleared_lines", 0)
    reward += LINE_CLEAR_REWARDS[min(cleared, 4)]

    # Board potential shaping
    curr_metrics = board_metrics(state["placed_blocks"])

    prev_phi = board_potential(prev_metrics)
    curr_phi = (
        0.0 if state["done"]
        else board_potential(curr_metrics)
    )

    reward += gamma * curr_phi - prev_phi

    # Action cost
    if not state["done"]:
        reward -= STEP_PENALTY

    # Invalid action
    if state.get("blocked_action", False) and not state["done"]:
        reward -= BLOCKED_ACTION_PENALTY

    # Game over
    if state["done"]:
        reward -= GAME_OVER_PENALTY

    return reward, curr_metrics