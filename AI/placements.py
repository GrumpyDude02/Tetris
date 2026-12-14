from collections import deque
from dataclasses import dataclass

import Globals as gp
from Primitives.GameActions import Action


ROWS = gp.BOARD_Y_CELL_NUMBER
COLS = gp.PLAYABLE_AREA_CELLS
FULL_ROW_MASK = (1 << COLS) - 1
SPAWN_X, SPAWN_Y = int(gp.SPAWN_LOCATION[0]), int(gp.SPAWN_LOCATION[1])


def _build_shape_rotations() -> dict[str, tuple[tuple[tuple[int, int], ...], ...]]:
    """Precompute exact (dx, dy) block offsets for all 4 rotations matching Tetrominos.SRS_rotate."""
    table: dict[str, tuple[tuple[tuple[int, int], ...], ...]] = {}
    for shape, (base_vecs, _) in gp.SHAPES.items():
        base = tuple((int(p.x), int(p.y)) for p in base_vecs)
        if shape == "O":
            table[shape] = (base, base, base, base)
            continue
        rots = [base]
        cur = base
        for _ in range(3):
            # Matches Tetrominos.SRS_rotate clockwise=True: (dx, dy) -> (-dy, dx)
            cur = tuple((-dy, dx) for dx, dy in cur)
            rots.append(cur)
        table[shape] = tuple(rots)
    return table


def _build_srs_kicks() -> dict[tuple[str, int, int], tuple[tuple[int, int], ...]]:
    """Precompute exact 5-test SRS kick (kx, ky) offsets from Globals.py for every (shape, old_r, new_r)."""
    kicks: dict[tuple[str, int, int], tuple[tuple[int, int], ...]] = {}
    for shape in gp.SHAPES.keys():
        if shape == "O":
            continue
        offset_list = gp.OFFSETS_I if shape == "I" else gp.OFFSETS_JLZST
        for old_r in range(4):
            for new_r in range(4):
                if old_r == new_r:
                    continue
                tests = []
                for i in range(5):
                    diff = offset_list[old_r][i] - offset_list[new_r][i]
                    tests.append((int(diff.x), int(diff.y)))
                kicks[(shape, old_r, new_r)] = tuple(tests)
    return kicks


SHAPE_ROTATIONS = _build_shape_rotations()
SRS_KICKS = _build_srs_kicks()

# Rotation transitions matching Action.ROTATE_CW, Action.ROTATE_CCW, Action.ROTATE_180
_ROT_TRANSITIONS = (
    (1, Action.ROTATE_CW),
    (-1, Action.ROTATE_CCW),
    (2, Action.ROTATE_180),
)


@dataclass(slots=True)
class Placement:
    """A BFS-verified reachable final lock placement and its resulting post-clear board."""

    shape: str
    px: int
    py: int
    rot: int
    cells: tuple[tuple[int, int], ...]
    use_hold: bool
    is_spin: bool
    cleared_lines: int
    after_masks: tuple[int, ...]
    after_next: tuple[str, ...]
    after_held: str | None
    is_game_over: bool
    landing_y: float
    level: int = 0
    fall_speed: float = gp.LEVEL_SPEED[0]


def placed_blocks_to_masks(placed_blocks) -> list[int]:
    """Convert Game.placed_blocks (2D list of Block|None) to a fast list of 10-bit row masks."""
    masks = [0] * ROWS
    for r in range(ROWS):
        row = placed_blocks[r]
        m = 0
        for c in range(COLS):
            if row[c] is not None:
                m |= 1 << c
        masks[r] = m
    return masks


def _fits(masks: list[int], offsets: tuple[tuple[int, int], ...], px: int, py: int) -> bool:
    for dx, dy in offsets:
        x = px + dx
        y = py + dy
        if x < 0 or x >= COLS or y < 0 or y >= ROWS:
            return False
        if masks[y] & (1 << x):
            return False
    return True


def _apply_lock_and_clear(
    masks: list[int], cells: tuple[tuple[int, int], ...]
) -> tuple[tuple[int, ...], int, bool]:
    """Lock the 4 cells into a copy of masks, clear full rows, and check game-over."""
    new_masks = masks.copy()
    for x, y in cells:
        new_masks[y] |= 1 << x

    kept = [m for m in new_masks if m != FULL_ROW_MASK]
    cleared = ROWS - len(kept)
    if cleared > 0:
        after = tuple([0] * cleared + kept)
    else:
        after = tuple(new_masks)

    # Matches Primitives.Game.game_over(placed_blocks, SPAWN_LOCATION[1])
    is_over = bool(after[SPAWN_Y - 1] or after[SPAWN_Y])
    return after, cleared, is_over


def _record_lock_candidate(
    seen_cells: dict[tuple[tuple[int, int], ...], Placement],
    masks: list[int],
    shape: str,
    px: int,
    py: int,
    rot: int,
    offs: tuple[tuple[int, int], ...],
    last_was_rot: bool,
    use_hold: bool,
    after_next: tuple[str, ...],
    after_held: str | None,
    level: int,
    fall_speed: float,
) -> None:
    cells = tuple(sorted((px + dx, py + dy) for dx, dy in offs))
    is_tuck_or_spin = False
    for cx, cy in cells:
        bit = 1 << cx
        for above_r in range(cy):
            if masks[above_r] & bit:
                is_tuck_or_spin = True
                break
        if is_tuck_or_spin:
            break
    if not is_tuck_or_spin and last_was_rot and shape == "T":
        corners = 0
        for dcx, dcy in ((-1, -1), (1, -1), (-1, 1), (1, 1)):
            ccx, ccy = px + dcx, py + dcy
            if ccx < 0 or ccx >= COLS or ccy < 0 or ccy >= ROWS or (masks[ccy] & (1 << ccx)):
                corners += 1
        if corners >= 3:
            is_tuck_or_spin = True

    existing = seen_cells.get(cells)
    if existing is None:
        after_masks, cleared, is_over = _apply_lock_and_clear(masks, cells)
        landing_y = sum(cy for _, cy in cells) / 4.0
        seen_cells[cells] = Placement(
            shape=shape,
            px=px,
            py=py,
            rot=rot,
            cells=cells,
            use_hold=use_hold,
            is_spin=is_tuck_or_spin,
            cleared_lines=cleared,
            after_masks=after_masks,
            after_next=after_next,
            after_held=after_held,
            is_game_over=is_over,
            landing_y=landing_y,
            level=level,
            fall_speed=fall_speed,
        )
    elif is_tuck_or_spin and not existing.is_spin:
        existing.is_spin = True


def _bfs_high_gravity(
    masks: list[int],
    shape: str,
    start_x: int,
    start_y: int,
    start_rot: int,
    use_hold: bool,
    after_next: tuple[str, ...],
    after_held: str | None,
    level: int,
    fall_speed: float,
    max_lock_resets: int = 15,
) -> list[Placement]:
    """
    Gravity-coupled BFS for high-speed levels (fall_speed >= 0.5, Levels 12-15):
    While falling in mid-air, gravity pulls the piece down 1 cell every `moves_per_drop`
    horizontal/rotation moves; once grounded, lock delay permits up to `max_lock_resets` surface moves.
    """
    rots = SHAPE_ROTATIONS[shape]
    if not _fits(masks, rots[start_rot], start_x, start_y):
        return []

    moves_per_drop = 1 if fall_speed >= 1.0 else 2
    can_rotate = shape != "O"
    seen_cells: dict[tuple[tuple[int, int], ...], Placement] = {}

    # State: (px, py, rot, air_phase, lock_used, last_was_rot)
    queue: deque[tuple[int, int, int, int, int, bool]] = deque([(start_x, start_y, start_rot, 0, 0, False)])
    best_lock: dict[tuple[int, int, int, int], int] = {(start_x, start_y, start_rot, 0): 0}

    def try_enqueue(nx: int, ny: int, nr: int, nphase: int, nlock: int, was_rot: bool) -> None:
        key = (nx, ny, nr, nphase)
        if nlock < best_lock.get(key, 999):
            best_lock[key] = nlock
            queue.append((nx, ny, nr, nphase, nlock, was_rot))

    while queue:
        px, py, rot, air_phase, lock_used, last_was_rot = queue.popleft()
        if lock_used > best_lock.get((px, py, rot, air_phase), 999):
            continue
        offs = rots[rot]
        grounded = not _fits(masks, offs, px, py + 1)

        if grounded:
            _record_lock_candidate(
                seen_cells, masks, shape, px, py, rot, offs, last_was_rot,
                use_hold, after_next, after_held, level, fall_speed,
            )
            if lock_used >= max_lock_resets:
                continue
        else:
            # Voluntary soft drop resets air_phase
            try_enqueue(px, py + 1, rot, 0, lock_used, False)

        # Horizontal moves (LEFT, RIGHT)
        for nx in (px - 1, px + 1):
            if _fits(masks, offs, nx, py):
                if grounded:
                    ny = py
                    nphase = 0
                    nlock = lock_used + 1
                    # Stepping off a ledge drops 1 cell under 1-cell/frame gravity
                    if moves_per_drop == 1 and _fits(masks, offs, nx, ny + 1):
                        ny += 1
                else:
                    ny = py
                    nlock = lock_used
                    nphase = air_phase + 1
                    if nphase >= moves_per_drop:
                        nphase = 0
                        if _fits(masks, offs, nx, ny + 1):
                            ny += 1
                try_enqueue(nx, ny, rot, nphase, nlock, False)

        # SRS rotations (CW, CCW, 180)
        if can_rotate:
            for delta_r, _ in _ROT_TRANSITIONS:
                new_r = (rot + delta_r) & 3
                new_offs = rots[new_r]
                for kx, ky in SRS_KICKS[(shape, rot, new_r)]:
                    nx = px + kx
                    ny = py + ky
                    if _fits(masks, new_offs, nx, ny):
                        if grounded:
                            nphase = 0
                            nlock = lock_used + 1
                            if moves_per_drop == 1 and _fits(masks, new_offs, nx, ny + 1):
                                ny += 1
                        else:
                            nlock = lock_used
                            nphase = air_phase + 1
                            if nphase >= moves_per_drop:
                                nphase = 0
                                if _fits(masks, new_offs, nx, ny + 1):
                                    ny += 1
                        try_enqueue(nx, ny, new_r, nphase, nlock, True)
                        break

    return list(seen_cells.values())


def _bfs_placements_for_shape(
    masks: list[int],
    shape: str,
    start_x: int,
    start_y: int,
    start_rot: int,
    use_hold: bool,
    after_next: tuple[str, ...],
    after_held: str | None,
    level: int = 0,
) -> list[Placement]:
    """
    Full BFS over LEFT, RIGHT, SOFT_DROP, ROTATE_CW, ROTATE_CCW, ROTATE_180
    using exact Globals.py SRS wall kicks to find every reachable lock pose (including spins & tucks).
    At high fall speeds (Levels 12-15, fall_speed >= 0.5), couples gravity into air moves.
    """
    level_idx = min(max(level, 0), len(gp.LEVEL_SPEED) - 1)
    fall_speed = gp.LEVEL_SPEED[level_idx]
    if fall_speed >= 0.5:
        return _bfs_high_gravity(
            masks, shape, start_x, start_y, start_rot,
            use_hold, after_next, after_held, level_idx, fall_speed,
        )

    rots = SHAPE_ROTATIONS[shape]
    if not _fits(masks, rots[start_rot], start_x, start_y):
        return []

    # Optimization: above top_occupied_row - 3 the board is completely open air, so any wall-valid
    # (x, safe_y, rot) is reachable through unobstructed space. Below safe_y we run full BFS so
    # every overhang tuck and SRS spin kick is discovered identically.
    top_occ = ROWS
    for r in range(ROWS):
        if masks[r]:
            top_occ = r
            break

    queue: deque[tuple[int, int, int, bool]] = deque()
    visited: set[tuple[int, int, int]] = set()

    safe_y = top_occ - 3
    if safe_y > start_y and start_y >= 2:
        num_rots = 1 if shape == "O" else 4
        for rot in range(num_rots):
            offs = rots[rot]
            min_dx = min(dx for dx, _ in offs)
            max_dx = max(dx for dx, _ in offs)
            for px in range(-min_dx, COLS - max_dx):
                pose = (px, safe_y, rot)
                visited.add(pose)
                queue.append((px, safe_y, rot, False))
    else:
        start_pose = (start_x, start_y, start_rot)
        visited.add(start_pose)
        queue.append((start_x, start_y, start_rot, False))

    can_rotate = shape != "O"
    seen_cells: dict[tuple[tuple[int, int], ...], Placement] = {}

    while queue:
        px, py, rot, last_was_rot = queue.popleft()
        offs = rots[rot]

        # 1. Down (SOFT_DROP): if blocked below, this pose is a valid lock position!
        if _fits(masks, offs, px, py + 1):
            nxt = (px, py + 1, rot)
            if nxt not in visited:
                visited.add(nxt)
                queue.append((px, py + 1, rot, False))
        else:
            _record_lock_candidate(
                seen_cells, masks, shape, px, py, rot, offs, last_was_rot,
                use_hold, after_next, after_held, level_idx, fall_speed,
            )

        # 2. Horizontal moves (LEFT, RIGHT)
        if _fits(masks, offs, px - 1, py):
            nxt = (px - 1, py, rot)
            if nxt not in visited:
                visited.add(nxt)
                queue.append((px - 1, py, rot, False))

        if _fits(masks, offs, px + 1, py):
            nxt = (px + 1, py, rot)
            if nxt not in visited:
                visited.add(nxt)
                queue.append((px + 1, py, rot, False))

        # 3. SRS Rotations (CW, CCW, 180) using exact first-valid-kick rule from Tetrominos.SRS_rotate
        if can_rotate:
            for delta_r, _ in _ROT_TRANSITIONS:
                new_r = (rot + delta_r) & 3
                new_offs = rots[new_r]
                for kx, ky in SRS_KICKS[(shape, rot, new_r)]:
                    nx = px + kx
                    ny = py + ky
                    if _fits(masks, new_offs, nx, ny):
                        nxt = (nx, ny, new_r)
                        if nxt not in visited:
                            visited.add(nxt)
                            queue.append((nx, ny, new_r, True))
                        break  # SRS only takes the first valid kick test

    return list(seen_cells.values())


def generate_placements(state: dict) -> list[Placement]:
    """
    Generate all reachable final placements for the current game state,
    including both playing the current piece and holding (when allowed),
    respecting high-level gravity when level >= 11.
    """
    masks = placed_blocks_to_masks(state["placed_blocks"])
    piece = state["current_piece"]
    next_shapes = state["next_shapes"]
    held_piece = state["held_piece"]
    switch_available = state["switch_available"]
    level = state.get("level", 0)

    curr_shape = piece.shape
    curr_x = int(piece.pivot[0])
    curr_y = int(piece.pivot[1])
    curr_rot = piece.rotation_index & 3
    next_queue = tuple(next_shapes[:5])
    next_after_empty_hold = tuple(next_shapes[1:6])
    next_0 = next_shapes[0] if len(next_shapes) > 0 else None
    held_shape = held_piece.shape if held_piece is not None else None

    # 1. Placements without hold
    placements = _bfs_placements_for_shape(
        masks=masks,
        shape=curr_shape,
        start_x=curr_x,
        start_y=curr_y,
        start_rot=curr_rot,
        use_hold=False,
        after_next=next_queue,
        after_held=held_shape,
        level=level,
    )

    # 2. Placements with hold (if hold is available)
    if held_piece is None:
        if next_0 is not None:
            placements.extend(
                _bfs_placements_for_shape(
                    masks=masks,
                    shape=next_0,
                    start_x=SPAWN_X,
                    start_y=SPAWN_Y,
                    start_rot=0,
                    use_hold=True,
                    after_next=next_after_empty_hold,
                    after_held=curr_shape,
                    level=level,
                )
            )
    elif switch_available and held_shape != curr_shape:
        placements.extend(
            _bfs_placements_for_shape(
                masks=masks,
                shape=held_shape,
                start_x=SPAWN_X,
                start_y=SPAWN_Y,
                start_rot=0,
                use_hold=True,
                after_next=next_queue,
                after_held=curr_shape,
                level=level,
            )
        )

    return placements


def reconstruct_path(placed_blocks, piece, placement: Placement) -> list[Action]:
    """
    Find the shortest real button sequence (HOLD, LEFT, RIGHT, SOFT_DROP, ROTATE_*, HARD_DROP)
    from spawn to `placement` so watch mode can animate the AI moving, tucking, and spinning live.
    """
    masks = placed_blocks_to_masks(placed_blocks)
    shape = placement.shape
    rots = SHAPE_ROTATIONS[shape]
    can_rotate = shape != "O"

    if placement.use_hold:
        start_x, start_y, start_rot = SPAWN_X, SPAWN_Y, 0
    else:
        start_x, start_y, start_rot = int(piece.pivot[0]), int(piece.pivot[1]), piece.rotation_index & 3

    target_cells = placement.cells
    start_pose = (start_x, start_y, start_rot)
    if not _fits(masks, rots[start_rot], start_x, start_y):
        return [Action.HOLD, Action.HARD_DROP] if placement.use_hold else [Action.HARD_DROP]

    queue: deque[tuple[int, int, int]] = deque([start_pose])
    parent: dict[tuple[int, int, int], tuple[tuple[int, int, int] | None, Action | None]] = {
        start_pose: (None, None)
    }

    def build_actions(end_pose: tuple[int, int, int], final_act: Action | None = None) -> list[Action]:
        acts: list[Action] = []
        if final_act is not None:
            acts.append(final_act)
        cur = end_pose
        while cur is not None:
            prev, act = parent[cur]
            if act is not None:
                acts.append(act)
            cur = prev
        acts.reverse()
        if placement.use_hold:
            acts.insert(0, Action.HOLD)
        return acts

    while queue:
        px, py, rot = queue.popleft()
        offs = rots[rot]

        # Check if straight HARD_DROP from this pose lands on the exact target cells
        drop_y = py
        while _fits(masks, offs, px, drop_y + 1):
            drop_y += 1
        landed_cells = tuple(sorted((px + dx, drop_y + dy) for dx, dy in offs))
        if landed_cells == target_cells:
            if drop_y == py:
                return build_actions((px, py, rot))
            return build_actions((px, py, rot), Action.HARD_DROP)

        # Horizontal moves
        for dx, act in ((-1, Action.LEFT), (1, Action.RIGHT)):
            nx = px + dx
            if _fits(masks, offs, nx, py):
                nxt = (nx, py, rot)
                if nxt not in parent:
                    parent[nxt] = ((px, py, rot), act)
                    queue.append(nxt)

        # SRS rotations
        if can_rotate:
            for delta_r, act in _ROT_TRANSITIONS:
                new_r = (rot + delta_r) & 3
                new_offs = rots[new_r]
                for kx, ky in SRS_KICKS[(shape, rot, new_r)]:
                    nx, ny = px + kx, py + ky
                    if _fits(masks, new_offs, nx, ny):
                        nxt = (nx, ny, new_r)
                        if nxt not in parent:
                            parent[nxt] = ((px, py, rot), act)
                            queue.append(nxt)
                        break

        # Soft drop (needed to reach overhang tucks & spins)
        if _fits(masks, offs, px, py + 1):
            nxt = (px, py + 1, rot)
            if nxt not in parent:
                parent[nxt] = ((px, py, rot), Action.SOFT_DROP)
                queue.append(nxt)

    # Fallback (should never happen since placement was generated by BFS)
    return [Action.HOLD, Action.HARD_DROP] if placement.use_hold else [Action.HARD_DROP]

