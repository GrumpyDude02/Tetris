import torch
import Globals as gp
from Tetrominos import Tetrominos
from AI.reward import board_metrics

BOARD_CHANNELS = 3
# Current (7) + Next 7 (49) + Held (8) + switch (1) + pose [x, y, drop_dist, rot(4), touch_L, touch_R] (9) = 74
META_DIM = 74
# Asymmetric Critic-only board summary features (never given to Actor)
CRITIC_EXTRA_DIM = 7
SHAPE_TO_IDX = {shape: i for i, shape in enumerate(gp.SHAPES.keys())}


def encode_board(placed_blocks, current_piece, rows: int, cols: int) -> torch.Tensor:
    # Human-like visual channels:
    # Channel 0: locked placed blocks
    # Channel 1: active falling piece
    # Channel 2: ghost shadow + locked placed blocks (board as it looks if dropped now)
    board = torch.zeros((BOARD_CHANNELS, rows, cols), dtype=torch.float32)

    for r in range(rows):
        row = placed_blocks[r]
        for c in range(cols):
            if row[c] is not None:
                board[0, r, c] = 1.0

    board[2] = board[0].clone()

    translate = (
        current_piece.project(placed_blocks)
        if current_piece.state in (Tetrominos.falling, Tetrominos.locking)
        else 0
    )

    for b in current_piece.blocks:
        c, r = int(b.map_pos[0]), int(b.map_pos[1])
        if 0 <= r < rows and 0 <= c < cols:
            board[1, r, c] = 1.0
        gr = r + translate
        if 0 <= gr < rows and 0 <= c < cols:
            board[2, gr, c] = 1.0

    return board


def encode_shapes(state: dict) -> torch.Tensor:
    meta = torch.zeros(META_DIM, dtype=torch.float32)
    piece = state["current_piece"]
    placed_blocks = state["placed_blocks"]

    # Current piece (0..6)
    meta[SHAPE_TO_IDX[piece.shape]] = 1.0

    # Next 7 pieces (7..55)
    for i, shape in enumerate(state["next_shapes"][:7]):
        meta[7 + i * 7 + SHAPE_TO_IDX[shape]] = 1.0

    # Held piece (56..63, where 63 = empty)
    if state["held_piece"] is not None:
        meta[56 + SHAPE_TO_IDX[state["held_piece"].shape]] = 1.0
    else:
        meta[63] = 1.0

    # Hold availability (64)
    meta[64] = 1.0 if state["switch_available"] else 0.0

    # Active piece pose & wall-contact cues (65..73)
    translate = (
        piece.project(placed_blocks)
        if piece.state in (Tetrominos.falling, Tetrominos.locking)
        else 0
    )
    meta[65] = float(piece.pivot[0]) / max(1, gp.PLAYABLE_AREA_CELLS - 1)
    meta[66] = float(piece.pivot[1]) / max(1, gp.BOARD_Y_CELL_NUMBER - 1)
    meta[67] = float(translate) / max(1, gp.BOARD_Y_CELL_NUMBER - 1)
    meta[68 + (piece.rotation_index % 4)] = 1.0
    meta[72] = 1.0 if piece.collide(gp.MOVES["left"], placed_blocks) else 0.0
    meta[73] = 1.0 if piece.collide(gp.MOVES["right"], placed_blocks) else 0.0

    return meta


def encode_critic_extra(placed_blocks, metrics: tuple | None = None) -> torch.Tensor:
    """Normalized structural board stats for the Asymmetric Critic (training only; Actor stays pure visual)."""
    if metrics is None:
        metrics = board_metrics(placed_blocks)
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
    return torch.tensor(
        [
            holes / 40.0,
            hole_depth / 100.0,
            sq_height / 4000.0,
            bumpiness / 40.0,
            height_dev / 60.0,
            row_transitions / 60.0,
            row_fill / 10.0,
        ],
        dtype=torch.float32,
    )


def encode_state(state: dict) -> tuple[torch.Tensor, torch.Tensor]:
    board = encode_board(
        state["placed_blocks"],
        state["current_piece"],
        gp.BOARD_Y_CELL_NUMBER,
        gp.PLAYABLE_AREA_CELLS,
    )
    meta = encode_shapes(state)
    return board, meta
