import torch
import Globals as gp
from AI.placements import COLS, Placement, ROWS, placed_blocks_to_masks


BOARD_CHANNELS = 2
NEXT_PIECES = 5
# Candidate afterstate metadata:
# next_5 (5*7=35) + held (8) + [cleared/4, tetris, is_spin, use_hold, landing_y/ROWS, is_game_over] (6)
# + board_stats (7) + fall_speed (1) = 57
CAND_META_DIM = NEXT_PIECES * 7 + 8 + 6 + 7 + 1
# Current-state Critic metadata:
# curr (7) + next_5 (35) + held (8) + switch_available (1) + board_stats (7) + fall_speed (1) = 59
STATE_META_DIM = 7 + NEXT_PIECES * 7 + 8 + 1 + 7 + 1

MAX_LEVEL_IDX = max(1, len(gp.LEVEL_SPEED) - 1)

SHAPE_TO_IDX = {shape: i for i, shape in enumerate(gp.SHAPES.keys())}

# Precomputed 10-bit row lookup tables (1024 entries) for fast encoding & metrics
_MASK_TO_ROW = torch.zeros((1 << COLS, COLS), dtype=torch.uint8)
_MASK_BITCOUNT = [0] * (1 << COLS)
_MASK_ROW_TRANSITIONS = [0] * (1 << COLS)
for _m in range(1 << COLS):
    _prev = 1
    _trans = 0
    _cnt = 0
    for _c in range(COLS):
        _filled = (_m >> _c) & 1
        if _filled:
            _MASK_TO_ROW[_m, _c] = 1
            _cnt += 1
        if _filled != _prev:
            _trans += 1
        _prev = _filled
    if not _prev:
        _trans += 1
    _MASK_BITCOUNT[_m] = _cnt
    _MASK_ROW_TRANSITIONS[_m] = _trans


def masks_metrics(masks: tuple[int, ...] | list[int]) -> tuple[int, int, int, int, float, int, float]:
    """Fast bitmask computation of the 7 structural board metrics (matches AI.reward.board_metrics[:7])."""
    heights = [0] * COLS
    holes = 0
    hole_depth = 0

    top_occ = ROWS
    for r in range(ROWS):
        if masks[r]:
            top_occ = r
            break

    max_height = ROWS - top_occ
    if max_height == 0:
        return (0, 0, 0, 0, 0.0, 0, 0.0)

    for c in range(COLS):
        bit = 1 << c
        found_block = False
        blocks_above = 0
        for r in range(top_occ, ROWS):
            if masks[r] & bit:
                if not found_block:
                    heights[c] = ROWS - r
                    found_block = True
                blocks_above += 1
            elif found_block:
                holes += 1
                hole_depth += blocks_above

    sq_height = sum(h * h for h in heights)
    bumpiness = sum(abs(heights[c] - heights[c + 1]) for c in range(COLS - 1))

    mean_h = sum(heights) / COLS
    height_dev = sum(abs(h - mean_h) for h in heights)

    row_transitions = 0
    row_fill = 0.0
    for r in range(top_occ, ROWS):
        m = masks[r]
        row_transitions += _MASK_ROW_TRANSITIONS[m]
        if m:
            ratio = _MASK_BITCOUNT[m] / COLS
            row_fill += (ratio * ratio) * (0.25 + 0.75 * (r / ROWS))

    return (
        holes,
        hole_depth,
        sq_height,
        bumpiness,
        height_dev,
        row_transitions,
        row_fill,
    )


def _fill_board_stats(meta: torch.Tensor, offset: int, metrics: tuple) -> None:
    holes, hole_depth, sq_height, bumpiness, height_dev, row_transitions, row_fill = metrics[:7]
    meta[offset + 0] = holes / 40.0
    meta[offset + 1] = hole_depth / 100.0
    meta[offset + 2] = sq_height / 4000.0
    meta[offset + 3] = bumpiness / 40.0
    meta[offset + 4] = height_dev / 60.0
    meta[offset + 5] = row_transitions / 60.0
    meta[offset + 6] = row_fill / 10.0


def encode_candidates(placements: list[Placement]) -> tuple[torch.Tensor, torch.Tensor]:
    """
    Encode all K reachable candidate placements into batched tensors:
      - cand_boards: (K, 2, ROWS, COLS) uint8
          Ch 0 = resulting locked board after line clears
          Ch 1 = 4-cell footprint of where the piece landed
      - cand_metas : (K, CAND_META_DIM) float32
    """
    k = len(placements)
    if k == 0:
        return (
            torch.zeros((0, BOARD_CHANNELS, ROWS, COLS), dtype=torch.uint8),
            torch.zeros((0, CAND_META_DIM), dtype=torch.float32),
        )

    cand_boards = torch.zeros((k, BOARD_CHANNELS, ROWS, COLS), dtype=torch.uint8)

    # Channel 0: vector-indexed post-clear boards for all K candidates at once
    all_masks = torch.tensor([p.after_masks for p in placements], dtype=torch.long)
    cand_boards[:, 0] = _MASK_TO_ROW[all_masks]

    # Channel 1 + Metadata built in pure Python lists (avoids ~1,000 PyTorch scalar dispatches/piece)
    c1_i: list[int] = []
    c1_y: list[int] = []
    c1_x: list[int] = []
    meta_rows: list[list[float]] = []

    inv_rows = 1.0 / ROWS
    held_off = NEXT_PIECES * 7          # 35
    feat_off = held_off + 8             # 43
    stat_off = feat_off + 6             # 49
    speed_off = stat_off + 7            # 56

    for i, p in enumerate(placements):
        for cx, cy in p.cells:
            if 0 <= cy < ROWS and 0 <= cx < COLS:
                c1_i.append(i)
                c1_y.append(cy)
                c1_x.append(cx)

        row = [0.0] * CAND_META_DIM

        # Next 5 upcoming pieces (0..34)
        for slot, shp in enumerate(p.after_next[:NEXT_PIECES]):
            row[slot * 7 + SHAPE_TO_IDX[shp]] = 1.0

        # Held piece (35..42, where 42 = empty)
        if p.after_held is not None:
            row[held_off + SHAPE_TO_IDX[p.after_held]] = 1.0
        else:
            row[held_off + 7] = 1.0

        # Placement features (43..48)
        row[feat_off + 0] = p.cleared_lines * 0.25
        row[feat_off + 1] = 1.0 if p.cleared_lines >= 4 else 0.0
        row[feat_off + 2] = 1.0 if p.is_spin else 0.0
        row[feat_off + 3] = 1.0 if p.use_hold else 0.0
        row[feat_off + 4] = p.landing_y * inv_rows
        row[feat_off + 5] = 1.0 if p.is_game_over else 0.0

        # Resulting board stats (49..55)
        holes, hole_depth, sq_height, bumpiness, height_dev, row_transitions, row_fill = masks_metrics(p.after_masks)
        row[stat_off + 0] = holes / 40.0
        row[stat_off + 1] = hole_depth / 100.0
        row[stat_off + 2] = sq_height / 4000.0
        row[stat_off + 3] = bumpiness / 40.0
        row[stat_off + 4] = height_dev / 60.0
        row[stat_off + 5] = row_transitions / 60.0
        row[stat_off + 6] = row_fill / 10.0

        # Physical fall speed capped at 1.0 cell/frame (56)
        row[speed_off] = 1.0 if p.fall_speed >= 1.0 else p.fall_speed
        meta_rows.append(row)

    if c1_i:
        cand_boards[c1_i, 1, c1_y, c1_x] = 1
    cand_metas = torch.tensor(meta_rows, dtype=torch.float32)

    return cand_boards, cand_metas


def encode_critic_state(state: dict, metrics: tuple | None = None) -> tuple[torch.Tensor, torch.Tensor]:
    """
    Encode the current pre-placement state for the Critic:
      - state_board: (2, ROWS, COLS) uint8
          Ch 0 = current locked placed blocks
          Ch 1 = current falling piece at spawn
      - state_meta : (STATE_META_DIM,) float32
    """
    masks = placed_blocks_to_masks(state["placed_blocks"])
    board = torch.zeros((BOARD_CHANNELS, ROWS, COLS), dtype=torch.uint8)
    board[0] = _MASK_TO_ROW[torch.tensor(masks, dtype=torch.long)]

    piece = state["current_piece"]
    for b in piece.blocks:
        c, r = int(b.map_pos[0]), int(b.map_pos[1])
        if 0 <= r < ROWS and 0 <= c < COLS:
            board[1, r, c] = 1

    meta = torch.zeros(STATE_META_DIM, dtype=torch.float32)

    # Current piece (0..6)
    meta[SHAPE_TO_IDX[piece.shape]] = 1.0

    # Next 5 upcoming pieces (7..41)
    for slot, shp in enumerate(state["next_shapes"][:NEXT_PIECES]):
        meta[7 + slot * 7 + SHAPE_TO_IDX[shp]] = 1.0

    # Held piece (42..49, where 49 = empty)
    held_off = 7 + NEXT_PIECES * 7
    if state["held_piece"] is not None:
        meta[held_off + SHAPE_TO_IDX[state["held_piece"].shape]] = 1.0
    else:
        meta[held_off + 7] = 1.0

    # Hold availability (50)
    meta[held_off + 8] = 1.0 if state["switch_available"] else 0.0

    # Current board stats (51..57)
    if metrics is None:
        metrics = masks_metrics(masks)
    _fill_board_stats(meta, held_off + 9, metrics)

    # Physical fall speed capped at 1.0 cell/frame (58)
    level = min(max(state.get("level", 0), 0), MAX_LEVEL_IDX)
    meta[held_off + 16] = min(1.0, gp.LEVEL_SPEED[level])

    return board, meta
