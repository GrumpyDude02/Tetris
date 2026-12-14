import pygame, random, Tools.functions as functions
from GameStates import GameStates
from Tools.Timer import Timer
from Tools.Particles import Particle
import Globals as gp
from Tetrominos import Tetrominos
import Block
from copy import deepcopy
from .GameActions import Action
from AI.reward import board_metrics, compute_reward
from AI.encoding import encode_candidates, encode_critic_state
from AI.placements import Placement, SHAPE_ROTATIONS, generate_placements, reconstruct_path
from AI.visualizer import RewardVisualizer

preview_pos = pygame.Vector2(1, 5)


elements_coor = {
    "board": (0, 0),
    "next_text": (0.70, 0.01666),
    "hold_text": (0.14, 0.40),
    "line_text": (0.065, 0.26),
    "level_text": (0.065, 0.173),
    "time": (0.065, 0.08),
    "score": (0.065, 0.7),
    "clearance_type": (0.065, 0.76),
    "preview_surface": (0.70, 0.07),
}

preview_tetrominos_pos = [[preview_pos.x, preview_pos.y + i] for i in range(0, 21, 3)]
preview_surf_scale = (4.5, 18)

HOLD_POS_H = 16


def shift_blocks_down(placed_blocks_ar: list[list[Block.block]], playable_field, cleared_row: int) -> None:
    for row in range(cleared_row - 1, -1, -1):
        for col in range(playable_field):
            block = placed_blocks_ar[row][col]
            if block:
                block.map_pos[1] += 1
                placed_blocks_ar[row + 1][col] = block
                placed_blocks_ar[row][col] = None


def check_line(placed_blocks_ar: list[list[Block.block]]) -> list:
    row_indexes = []
    for row, lines in enumerate(placed_blocks_ar):
        if all(item for item in lines):
            for item in lines:
                item.color = (255, 255, 255)
                item.spacing = 0
            row_indexes.append(row)
    return row_indexes


def game_over(placed_blocks_ar, spawn_column) -> bool:
    if any(block for block in placed_blocks_ar[spawn_column - 1]):
        return True
    if any(block for block in placed_blocks_ar[spawn_column]):
        return True
    return False


def reset_board(placed_blocks: int, tetrominos: int):
    for row in range(len(placed_blocks)):
        for col in range(len(placed_blocks[row])):
            placed_blocks[row][col] = None
    tetrominos.clear()


class Game:
    ALLOW_PAUSE = False
    start_time = 0
    last_time = 0
    drop_effect_last_tick = 0
    drop_effect_time = 10
    resumed = "resumed"
    paused = "paused"
    initialized = "initialized"
    animation_start_time = 0
    col_index_left = 4
    col_index_right = 5
    clear_animation_time = 75

    # Modes
    Classic = "Classic"
    Custom = "Custom"
    Dig = "Dig"
    Practice = "Practice"

    def set_state(self, new_state, pending_state: str = None, last_played_mode=None):
        self.game.set_state(new_state, pending_state, last_played_mode)

    def init_surfaces(self) -> None:
        self.main_surface = functions.generate_surf((self.settings.width, self.settings.height))
        self.board_surface = functions.generate_surf(
            (self.settings.board_width, self.settings.board_height), color_key=(0, 0, 0)
        )
        self.preview_surface = functions.generate_surf(
            (preview_surf_scale[0] * self.settings.cell_size, preview_surf_scale[1] * self.settings.cell_size),
            None,
            (0, 0, 0),
        )
        self.clearance_type_surf = functions.generate_surf(
            (int(0.20 * self.settings.width), int(0.3 * self.settings.height)), color_key=(0, 0, 0)
        )

        self.shadow_surf = functions.generate_surf((12 * self.settings.cell_size, self.settings.height), 80, (0, 0, 0))
        self.transparent_board = functions.generate_surf((self.settings.board_width, self.settings.board_height), 180)
        self.transparent_prev = functions.generate_surf(
            (preview_surf_scale[0] * self.settings.cell_size, preview_surf_scale[1] * self.settings.cell_size), 180
        )
        self.drop_effect_surface = functions.generate_surf(
            (self.settings.board_width, self.settings.board_height), 255, (0, 0, 0)
        )
        self.clearance_type_surf.set_alpha(255)

        self.preview_rect = self.preview_surface.get_rect()

        self.hold_rect_pos = (
            (elements_coor["hold_text"][0] - 0.015) * self.settings.width,
            (elements_coor["hold_text"][1] + 0.05) * self.settings.height,
        )
        self.held_piece_pos = (
            (self.hold_rect_pos[0] + (self.settings.cell_size * 6) / 2.5) // self.settings.cell_size,
            (self.hold_rect_pos[1] + (self.settings.cell_size * 6)) // self.settings.cell_size,
        )

    def init_queue(self):
        self.index = 1
        # shuffling
        random.shuffle(self.shapes_list)
        self.next_shapes = [shape for shape in self.shapes_list]
        self.current_piece = Tetrominos(gp.SPAWN_LOCATION, self.next_shapes.pop(0), self.settings.cell_size)
        random.shuffle(self.shapes_list)
        self.next_shapes.append(self.shapes_list[0])
        self.preview_tetrominos = [
            Tetrominos(
                ((preview_surf_scale[0] - gp.SHAPES_DIM[shape][0] - gp.MIN_SHAPES_BLOCK_POS[shape][0]) / 2, pos[1]),
                shape,
                self.settings.cell_size * 0.80,
                state=0,
            )
            for pos, shape in zip(preview_tetrominos_pos, self.shapes_list)
        ]

    def generate_stars(self):
        self.stars = [
            Particle(
                [random.randint(0, self.settings.width), random.randint(0, self.settings.height)],
                (0, 0),
                None,
                random.uniform(0.5, 2),
                None,
            )
            for k in range(random.randint(100, 500))
        ]

    def __init__(self, game, state, shape: str = None) -> None:
        self.animate_line_clear = False
        self.shape = shape
        self.animate_line_clear = False
        self.game = game
        self.settings = self.game.settings
        self.sound = self.game.sound
        self.init_surfaces()
        self.score = self.level = self.cleared_lines = self.combo = self.current_time = self.dt = 0
        self.timer = Timer()
        self.mode_state = state
        self.shapes_list = list(gp.SHAPES.keys())
        self.last_spin_kick = ""
        self.clearance_type = ""
        self.blit_offset = [0, 0]
        self.destroy = []
        self.tetrominos = []
        self.blocks_to_draw = []
        self.particles = []
        self.switch_available = False
        self.do_fade = True
        self.increment_level = True
        self.drop_effect = None
        self.completed_sets = 1
        self.cleared_rows = 0
        self.preview_tetrominos = self.current_piece = self.curr_drop_score = self.placed_blocks = self.held_piece = None
        self.reward_visualizer = RewardVisualizer()
        self.generate_stars()

    def init_mode(self, data: dict):
        self.mode = data.get("Mode")
        self.level = data.get("Level")
        self.shape = data.get("Shape")
        self.completed_sets = 0
        self.increment_level = not data["LockSpeed"]

        if self.shape == "All":
            self.init_queue()
            self.set_shapes()
        else:
            self.shape = data.get("Shape")
            self.current_piece = Tetrominos(gp.SPAWN_LOCATION, self.shape, self.settings.cell_size)
            self.preview_tetrominos = [
                Tetrominos(
                    (
                        (preview_surf_scale[0] - gp.SHAPES_DIM[self.shape][0] - gp.MIN_SHAPES_BLOCK_POS[self.shape][0]) / 2,
                        pos[1],
                    ),
                    self.shape,
                    self.settings.cell_size * 0.8,
                    state=0,
                )
                for pos in preview_tetrominos_pos
            ]

        self.blocks_to_draw = []
        self.placed_blocks = deepcopy(data.get("Grid"))
        if self.placed_blocks is None:
            self.placed_blocks = [[None for i in range(gp.PLAYABLE_AREA_CELLS)] for j in range(gp.BOARD_Y_CELL_NUMBER)]

        if self.mode is Game.Custom or self.mode is Game.Practice:
            self.blocks_to_draw = []
            for row in self.placed_blocks:
                for block in row:
                    if block is not None:
                        block.width = self.settings.cell_size
                        self.blocks_to_draw.append(block)

        elif self.mode is Game.Dig:
            self.placed_blocks = [[None for i in range(gp.PLAYABLE_AREA_CELLS)] for j in range(gp.BOARD_Y_CELL_NUMBER)]
            random_block_index = previous_random_index = None
            for i in range(gp.BOARD_Y_CELL_NUMBER - 1, 10, -1):
                for j in range(gp.PLAYABLE_AREA_CELLS):
                    self.placed_blocks[i][j] = Block.block(
                        pygame.Vector2(j, i), self.game.settings.cell_size, (180, 180, 180), None
                    )
                    self.blocks_to_draw.append(self.placed_blocks[i][j])
                while random_block_index == previous_random_index:
                    random_block_index = random.randint(0, gp.PLAYABLE_AREA_CELLS - 1)

                previous_random_index = random_block_index
                self.blocks_to_draw.remove(self.placed_blocks[i][random_block_index])
                self.placed_blocks[i][random_block_index] = None

    def reset_game(self) -> None:
        reset_board(self.placed_blocks, self.tetrominos)
        self.timer.reset()
        self.level = self.cleared_lines = self.score = 0
        self.completed_sets = 0
        Game.col_index_left = 4
        Game.col_index_right = 5
        self.animate_line_clear = False
        self.held_piece = None
        self.last_spin_kick = ""
        self.destroy = []
        self.particles = []
        self.generate_stars()

    def set_shapes(self):
        for shape, tetromino in zip(self.next_shapes, self.preview_tetrominos):
            tetromino.set_shape(shape, preview_surf_scale, True, False)

    def swap_pieces(self) -> None:
        if self.current_piece.state not in (Tetrominos.falling, Tetrominos.locking):
            return
        if self.held_piece is None:
            self.current_piece.rest_lock_timer(self.current_time)
            self.current_piece.state = Tetrominos.is_held
            self.held_piece = deepcopy(self.current_piece)

            self.held_piece.set_pos(self.held_piece_pos)

        elif self.switch_available:
            self.current_piece.rest_lock_timer(self.current_time)
            temp = self.current_piece
            self.current_piece = self.held_piece
            self.held_piece = temp
            self.current_piece.set_pos(gp.SPAWN_LOCATION)
            self.current_piece.state = Tetrominos.falling

            self.held_piece.set_pos(self.held_piece_pos)
            self.held_piece.state = Tetrominos.is_held

            self.switch_available = False

    def render_timer(self) -> pygame.Surface:
        int_timer = round(self.timer.time)
        time = self.game.main_font.render(
            f"TIME : {(int_timer//1000)//60:02d}:{(int_timer//1000)%60:02d}:{(int_timer//10)%100:02d}",
            True,
            gp.WHITE,
        )
        return time

    def resize(self) -> None:
        self.init_surfaces()
        self.generate_stars()
        if self.current_piece is not None:
            self.current_piece.resize(self.settings.cell_size)
            # self.current_piece.set_pos(gp.SPAWN_LOCATION)
        if self.held_piece:
            self.held_piece.resize(self.settings.cell_size)
            self.held_piece.set_pos((self.held_piece_pos))
        for tetrmino in self.tetrominos:
            tetrmino.resize(self.settings.cell_size)
        if self.preview_tetrominos is not None:
            for preview_piece in self.preview_tetrominos:
                preview_piece.resize(self.settings.cell_size * 0.80)
        if self.blocks_to_draw:
            for block in self.blocks_to_draw:
                block.resize(self.settings.cell_size)

    def update_HUD(self, isSet: bool, cleared_lines: int, score_list: list) -> None:
        if self.current_piece.collision_direction[1] == True:
            if self.current_piece.collision_direction[0] == "right":
                self.blit_offset[0] = 0.25 * self.settings.cell_size
                self.current_piece.collision_direction = [None, None]
            elif self.current_piece.collision_direction[0] == "left":
                self.blit_offset[0] = -0.25 * self.settings.cell_size
                self.current_piece.collision_direction = [None, None]

        if self.curr_drop_score is not None:
            if self.curr_drop_score[0] is True:
                self.score += self.curr_drop_score[1] * 2
                self.blit_offset[1] = 0.4 * self.settings.cell_size

                min_x = min(self.current_piece.blocks, key=lambda x: x.map_pos[0]).map_pos[0]
                min_y = min(self.current_piece.blocks, key=lambda x: x.map_pos[1]).map_pos[1]
                max_x = max(self.current_piece.blocks, key=lambda x: x.map_pos[0]).map_pos[0]
                max_y = max(self.current_piece.blocks, key=lambda x: x.map_pos[1]).map_pos[1]

                self.drop_effect = pygame.Rect(
                    (min_x + 1) * self.settings.cell_size,
                    (min_y - 3 - self.curr_drop_score[1]) * self.settings.cell_size,
                    (max_x - min_x + 1) * self.settings.cell_size,
                    (max_y - (min_y - 1 - self.curr_drop_score[1])) * self.settings.cell_size,
                )
                self.drop_effect_surface.set_alpha(225)

            elif self.curr_drop_score[0] is False:
                self.score += self.curr_drop_score[1]
            elif self.curr_drop_score[0] is None and self.curr_drop_score[2] != 0:
                if all([self.current_piece.collide(direction, self.placed_blocks) for direction in gp.MOVES.values()]):
                    self.last_spin_kick = f"{self.current_piece.shape}-SPIN\n"
                else:
                    self.last_spin_kick = ""
        if cleared_lines > 0:
            self.combo += 1
            self.clearance_type_surf.set_alpha(255)
            self.score += score_list[cleared_lines - 1] * (self.level + 1)
            match cleared_lines:
                case 1:
                    self.clearance_type = "Single\n"
                    self.sound.play("clear")
                case 2:
                    self.clearance_type = "Double\n"
                    self.sound.play("clear1")
                case 3:
                    self.clearance_type = "Triple\n"
                    self.sound.play("clear2")
                case 4:
                    self.clearance_type = "Tetris\n"
                    self.sound.play("clear3")
            self.clearance_type += f"{self.last_spin_kick}"
            self.last_spin_kick = ""

            if self.combo > 1:
                self.clearance_type += f"combo x{self.combo}"
                self.score += (self.level + 1) * 50 * self.combo
        elif isSet:
            self.combo = 0
            self.last_spin_kick = ""
        self.cleared_lines += cleared_lines

    def draw(self):
        self.main_surface.fill(gp.BLACK)
        for particle in self.stars:
            pygame.draw.circle(self.main_surface, particle.color, particle.pos, particle.size)
        self.draw_board()
        self.draw_HUD()
        if self.reward_visualizer and self.reward_visualizer.visible:
            preview_right = int(
                elements_coor["preview_surface"][0] * self.settings.width
                + preview_surf_scale[0] * self.settings.cell_size
            )
            margin = max(10, int(0.01 * self.settings.width))
            viz_x = preview_right + margin
            viz_w = self.settings.width - viz_x - margin
            viz_y = int(0.04 * self.settings.height)
            viz_h = self.settings.height - 2 * viz_y
            self.reward_visualizer.draw(self.main_surface, pygame.Rect(viz_x, viz_y, viz_w, viz_h))
        self.game.screen.blit(self.main_surface, (0, 0))

    def draw_HUD(self, target_lines: str = "\u221E") -> None:
        preview_surf_pos = (
            int(elements_coor["preview_surface"][0] * self.settings.width),
            int(elements_coor["preview_surface"][1] * self.settings.height),
        )
        self.preview_surface.fill(gp.BLACK)

        pygame.draw.rect(self.preview_surface, (96, 96, 96), self.preview_rect, int(self.settings.cell_size * 0.12))
        self.clearance_type_surf.fill(gp.BLACK)
        a = self.clearance_type_surf.get_alpha()
        curr_time = self.timer.current_time() * 1000
        if a > 0 and curr_time - Game.last_time > 25:
            self.clearance_type_surf.set_alpha(a - 5)
            Game.last_time = curr_time

        LINES = self.game.main_font.render(f"LINES : {self.cleared_lines} / {target_lines}", True, gp.WHITE)
        LEVEL = self.game.main_font.render(f"LEVEL : {self.level + 1}", True, gp.WHITE)
        HOLD = self.game.main_font.render("HOLD : ", True, gp.WHITE)
        NEXT = self.game.main_font.render("NEXT : ", True, gp.WHITE)
        SCORE = self.game.main_font.render(f"SCORE : {self.score}", True, gp.WHITE)
        line_clear_type = self.game.main_font.render(self.clearance_type, True, gp.WHITE)
        self.clearance_type_surf.blit(line_clear_type, (0, 0))
        if self.held_piece:
            self.held_piece.draw(self.main_surface)
        for preview in self.preview_tetrominos:
            preview.draw(self.preview_surface, None, self.placed_blocks)
        self.main_surface.fblits(
            (
                (HOLD,
                    (
                    int(elements_coor["hold_text"][0] * self.settings.width),
                    int(elements_coor["hold_text"][1] * self.settings.height),
                    )
            ),
                (NEXT,
                (
                    int(elements_coor["next_text"][0] * self.settings.width),
                    int(elements_coor["next_text"][1] * self.settings.height),
                )
                ),
                (self.render_timer(),
                    (
                    int(elements_coor["time"][0] * self.settings.width),
                    int(elements_coor["time"][1] * self.settings.height),
                    )
                ),
                (LEVEL,
                    (
                    int(elements_coor["level_text"][0] * self.settings.width),
                    int(elements_coor["level_text"][1] * self.settings.height),
                    )
                ),
                (LINES,
                    (
                    int(elements_coor["line_text"][0] * self.settings.width),
                    int(elements_coor["line_text"][1] * self.settings.height),
                    )
                ),
                (self.transparent_prev,preview_surf_pos),
                (self.preview_surface,preview_surf_pos),
                (self.preview_surface,preview_surf_pos),
                (SCORE,(int(elements_coor["score"][0] * self.settings.width), int(elements_coor["score"][1] * self.settings.height))),
                (self.clearance_type_surf,(int(elements_coor["clearance_type"][0] * self.settings.width),int(elements_coor["clearance_type"][1] * self.settings.height)))
            )
        )
        if self.blit_offset[0] > 0:
            self.blit_offset[0] = self.blit_offset[0] - self.dt * 2.5 * self.settings.cell_size
        if self.blit_offset[0] < 0:
            self.blit_offset[0] = self.blit_offset[0] + self.dt * 2.5 * self.settings.cell_size

        if self.blit_offset[1] > 0:
            self.blit_offset[1] -= self.dt * 5 * self.settings.cell_size
        if self.blit_offset[1] < 0:
            self.blit_offset[1] += self.dt * 5 * self.settings.cell_size

    def draw_board(self) -> None:
        self.board_surface.fill(gp.BLACK)
        self.shadow_surf.fill(gp.BLACK)
        self.drop_effect_surface.fill(gp.BLACK)

        b = self.drop_effect_surface.get_alpha()
        curr_time = self.timer.current_time() * 1000
        if b > 0 and curr_time - Game.drop_effect_last_tick > Game.drop_effect_time and self.drop_effect:
            amount_x = int(350 * self.dt)
            amount_y = int(1200 * self.dt)

            self.drop_effect.x += amount_x
            self.drop_effect.width -= 2 * amount_x

            self.drop_effect.y += amount_y
            self.drop_effect.height -= amount_y

            self.drop_effect_surface.set_alpha(b - 5)
            Game.drop_effect_last_tick = curr_time
            pygame.draw.rect(self.drop_effect_surface, (255, 255, 255), self.drop_effect)

        self.current_piece.draw(self.board_surface, self.shadow_surf, self.placed_blocks)
        functions.draw_rects(self.board_surface, self.game.settings.grid, (96, 96, 96))  # drawing borders

        for block in self.blocks_to_draw:
            block.draw(self.board_surface)
        for tetromino in self.tetrominos:
            tetromino.draw(self.board_surface, None, self.placed_blocks)
            if tetromino.destroy:
                self.destroy.append(tetromino)
        self.board_surface.fblits(((self.shadow_surf, (0, 0)),(self.drop_effect_surface, (0, 0))))
        self.draw_particles()

        pos = (
            int(elements_coor["board"][0] * self.settings.width) + self.settings.offset[0] + self.blit_offset[0],
            int(elements_coor["board"][1] * self.settings.height) + self.settings.offset[1] + self.blit_offset[1],
        )
        self.main_surface.fblits(((self.transparent_board,pos),(self.board_surface,pos)))

    def draw_particles(self):
        for particle in self.particles:
            pygame.draw.circle(self.board_surface, particle.color, particle.pos, particle.size)

    def fade(self, direction, condition):
        last_tick = 0
        current_time = pygame.time.get_ticks()
        while condition(self.game.alpha) and self.do_fade:
            if current_time - last_tick > 10:
                if direction == "in":
                    self.game.alpha -= 20
                elif direction == "out":
                    self.game.alpha += 20
                last_tick = current_time
                self.game.transition_surface.set_alpha(self.game.alpha)
            current_time = pygame.time.get_ticks()
            pygame.display.set_caption("Tetris FPS:" + str(round(self.game.clock.get_fps())))
            self.draw()
            self.game.screen.blit(self.game.transition_surface, (0, 0))
            pygame.display.flip()

    def start_clear_animation(self):
        Game.animation_start_time = self.current_time
        self.animate_line_clear = True

    def clear_lines(self):
        if not (self.animate_line_clear and self.cleared_rows):
            return
        if self.current_time - Game.animation_start_time < Game.clear_animation_time:
            return
        for i in self.cleared_rows:
            if self.placed_blocks[i][Game.col_index_left].tetromino is not None:
                self.placed_blocks[i][Game.col_index_left].tetromino.blocks.remove(
                    self.placed_blocks[i][Game.col_index_left]
                )
            elif self.blocks_to_draw is not None:
                self.blocks_to_draw.remove(self.placed_blocks[i][Game.col_index_left])

            if self.placed_blocks[i][Game.col_index_right].tetromino is not None:
                self.placed_blocks[i][Game.col_index_right].tetromino.blocks.remove(
                    self.placed_blocks[i][Game.col_index_right]
                )
            elif self.blocks_to_draw is not None:
                self.blocks_to_draw.remove(self.placed_blocks[i][Game.col_index_right])

            left_block = self.placed_blocks[i][Game.col_index_left]
            right_block = self.placed_blocks[i][Game.col_index_right]
            particle_number = random.randint(5, 15)

            for k in range(particle_number):
                self.particles.append(
                    Particle(
                        [
                            left_block.sc_pos[0] + self.settings.cell_size // 2,
                            left_block.sc_pos[1] + self.settings.cell_size // 2,
                        ],
                        [random.randint(-100, 100), random.randint(-300, 100)],
                        2000,
                        random.randrange(round(self.settings.cell_size * 0.15), round(self.settings.cell_size * 0.35)),
                        self.current_time,
                        [random.randint(-250, 250), random.randint(500, 1000)],
                        color=left_block.tetromino.color if left_block.tetromino is not None else (50, 50, 50),
                    )
                )
                self.particles.append(
                    Particle(
                        [
                            right_block.sc_pos[0] + self.settings.cell_size // 2,
                            right_block.sc_pos[1] + self.settings.cell_size // 2,
                        ],
                        [random.randint(-100, 100), random.randint(-300, 100)],
                        2000,
                        random.randrange(round(self.settings.cell_size * 0.15), round(self.settings.cell_size * 0.35)),
                        self.current_time,
                        [random.randint(-250, 250), random.randint(500, 1000)],
                        color=right_block.tetromino.color if right_block.tetromino is not None else (50, 50, 50),
                    )
                )
            self.placed_blocks[i][Game.col_index_left] = None
            self.placed_blocks[i][Game.col_index_right] = None
        lines = len(self.cleared_rows)
        self.blit_offset[0] += random.uniform(-lines * 2.5, lines * 2.5)
        self.blit_offset[1] += random.uniform(-lines, lines * 2)
        Game.animation_start_time = self.current_time
        Game.col_index_left -= 1
        Game.col_index_right += 1
        if Game.col_index_right == gp.PLAYABLE_AREA_CELLS:
            Game.col_index_right = 5
            Game.col_index_left = 4
            self.animate_line_clear = False
            for i in self.cleared_rows:
                shift_blocks_down(self.placed_blocks, gp.PLAYABLE_AREA_CELLS, i)
            return

    def clear_lines_instant(self, cleared_rows: list[int]) -> None:
        for row in cleared_rows:
            for col in range(gp.PLAYABLE_AREA_CELLS):
                block = self.placed_blocks[row][col]
                if block is not None:
                    if block.tetromino is not None and block in block.tetromino.blocks:
                        block.tetromino.blocks.remove(block)
                    elif self.blocks_to_draw and block in self.blocks_to_draw:
                        self.blocks_to_draw.remove(block)
                    self.placed_blocks[row][col] = None
        for row in cleared_rows:
            shift_blocks_down(self.placed_blocks, gp.PLAYABLE_AREA_CELLS, row)

    def update(self, fixed_dt: float = None, headless: bool = False, training : bool = False):
        self.destroy = []
        cleared_rows_num = 0
        wasSet = False
        prev_score = self.score

        if fixed_dt is None:
            self.current_time = self.timer.current_time() * 1000
            self.timer.update_dt()
            self.dt = min(self.timer.delta_time(), 0.066)
            self.timer.update_timer()
            self.game.clock.tick(gp.FPS)    
        else:
            self.dt = fixed_dt
            self.current_time += self.dt * 1000.0

        if not headless:
            for particle in self.particles[:]:
                particle.update(self.dt, 5, self.current_time)
                if particle.done:
                    self.particles.remove(particle)

            for star in self.stars:
                star.pos[1] += 20 * self.dt
                if star.pos[1] > self.settings.height + 10:
                    star.pos = [random.randint(0, self.settings.width), -50]

        # 3. Piece locking & queue updates
        if self.current_piece.state == Tetrominos.is_set:
            wasSet = True
            self.cleared_rows = check_line(self.placed_blocks)
            cleared_rows_num = len(self.cleared_rows)

            if cleared_rows_num > 0:
                if headless:
                    self.clear_lines_instant(self.cleared_rows)
                else:
                    self.start_clear_animation()

            
            self.tetrominos.append(self.current_piece)

            if self.mode is Game.Classic or self.shape == "All":
                self.current_piece = self.update_queue()
                self.set_shapes()
            else:
                self.current_piece = Tetrominos(gp.SPAWN_LOCATION, self.shape, self.settings.cell_size)
            self.switch_available = True

        elif self.current_piece.state == Tetrominos.is_held:
            if self.mode is Game.Classic or self.shape == "All":
                self.current_piece = self.update_queue()
                
                self.set_shapes()
            else:
                self.current_piece = Tetrominos(gp.SPAWN_LOCATION, self.shape, self.settings.cell_size)
            self.switch_available = False

        if self.increment_level and self.level < len(gp.LEVEL_SPEED) - 1 and self.cleared_lines > (self.completed_sets + 1) * 10:
            self.level += 1
            self.completed_sets += 1

        # 4. Line clear animation & HUD/score update
        if not headless:
            self.clear_lines()
        self.update_HUD(wasSet, cleared_rows_num, gp.LINE_NUMBER_SCORE)

        # 5. Active piece gravity & locking
        if not self.animate_line_clear:
            sounds = None if headless else self.sound
            self.current_piece.update(self.level, self.dt, self.current_time, self.placed_blocks, sounds)

        for tetromino in self.destroy[:]:
            self.destroy.remove(tetromino)

        done = game_over(self.placed_blocks, gp.SPAWN_LOCATION[1])
        if done and not training:
            self.set_state(GameStates.game_over, self.mode_state)

        return {
                "placed_blocks": self.placed_blocks,
                "held_piece": self.held_piece,
                "current_piece": self.current_piece,
                "next_shapes": self.next_shapes,
                "switch_available": self.switch_available,
                "level": self.level,
                "prev_score": prev_score,
                "score": self.score,
                "cleared_lines": cleared_rows_num,
                "piece_placed": wasSet,
                "animate_line_clear": self.animate_line_clear,
                "done": done,
            }


    def get_input(self) -> list[Action]:
        actions = []
        events = pygame.event.get()

        for event in events:
            if event.type == pygame.QUIT:
                self.set_state(GameStates.quitting)
            elif event.type == pygame.ACTIVEEVENT:
                if event.state == 2 and Game.ALLOW_PAUSE:
                    self.state = Game.paused
                    self.set_state(GameStates.paused, last_played_mode=self.mode_state)
            elif event.type == pygame.VIDEORESIZE:
                self.settings.set_resolution((event.w, event.h))
                self.set_state(GameStates.changing_res, self.mode_state)
                return []
            elif event.type == pygame.KEYDOWN:
                if event.key == pygame.K_ESCAPE and Game.ALLOW_PAUSE:
                    self.set_state(GameStates.paused, last_played_mode=self.mode_state)
                    self.timer.pause_timer()
                    self.music_paused = True
                elif event.key == pygame.K_r:
                    self.set_state(GameStates.game_over)
                elif event.key == pygame.K_c:
                    actions.append(Action.HOLD)
                elif event.key == pygame.K_UP:
                    actions.append(Action.ROTATE_CW)
                elif event.key == pygame.K_z:
                    actions.append(Action.ROTATE_CCW)
                elif event.key == pygame.K_a:
                    actions.append(Action.ROTATE_180)
                elif event.key == pygame.K_SPACE:
                    actions.append(Action.HARD_DROP)

        keys = pygame.key.get_pressed()
        if keys[pygame.K_RIGHT]:
            actions.append(Action.RIGHT)
        if keys[pygame.K_LEFT]:
            actions.append(Action.LEFT)
        if keys[pygame.K_DOWN]:
            actions.append(Action.SOFT_DROP)

        return actions

    def apply_actions(self, actions: list[Action], headless: bool = False, instant_move: bool = False):
        self.curr_drop_score = None
        if self.animate_line_clear:
            return

        sounds = None if headless else self.sound

        if Action.HOLD in actions:
            if sounds and (self.switch_available or self.held_piece is None):
                sounds.play("hold")
            self.swap_pieces()

        if self.current_piece.state in (Tetrominos.falling, Tetrominos.locking):
            self.curr_drop_score = self.current_piece.apply_actions(
                actions, self.current_time, self.placed_blocks, self.dt, sounds, instant_move=instant_move
            )

    def update_queue(self) -> Tetrominos:
        shape = self.next_shapes.pop(0)
        self.next_shapes.append(self.shapes_list[self.index])
        self.index = (self.index + 1) % 7
        if self.index == 0:
            random.shuffle(self.shapes_list)
        return Tetrominos(gp.SPAWN_LOCATION, shape, self.settings.cell_size)

    def apply_placement(self, placement: Placement) -> dict:
        """Apply a BFS-verified final lock placement (including hold, tucks, and SRS spins)."""
        self.curr_drop_score = None

        if placement.use_hold:
            if self.held_piece is None:
                self.swap_pieces()
                # Pop next piece into current_piece so it matches placement.shape
                self.update(fixed_dt=1.0 / 60.0, headless=True, training=True)
            elif self.switch_available:
                self.swap_pieces()

        piece = self.current_piece
        piece.pivot = pygame.Vector2(placement.px, placement.py)
        piece.rotation_index = placement.rot
        offsets = SHAPE_ROTATIONS[placement.shape][placement.rot]
        for blk, (dx, dy) in zip(piece.blocks, offsets):
            blk.map_pos = pygame.Vector2(placement.px + dx, placement.py + dy)

        if placement.is_spin:
            self.last_spin_kick = f"{placement.shape}-SPIN\n"

        piece.animate = False
        piece.reset_color()
        piece.set_blocks(self.placed_blocks)

        return self.update(fixed_dt=1.0 / 60.0, headless=True, training=True)

    def train_loop(self, agent, num_steps: int = None, render: bool = True, save_every: int = 10, render_fps: int = 15):
        if num_steps is None:
            num_steps = agent.steps

        step = 0
        episode = 0
        updates = 0
        best_lines = 0
        eval_mode = False
        draw_interval_ms = int(1000 / max(1, render_fps))
        last_draw_ms = 0
        state = self.update(fixed_dt=1.0 / 60.0, headless=True, training=True)
        prev_metrics = board_metrics(state["placed_blocks"])

        while self.game.state == self.mode_state:
            # 1. Keep Pygame responsive (E: eval argmax/train, W: watch mode, R: fast/render, V: reward chart, S: save)
            for event in pygame.event.get():
                if event.type == pygame.QUIT:
                    agent.save_models()
                    print("Saved PPO checkpoint on exit.")
                    self.set_state(GameStates.quitting)
                    return
                elif event.type == pygame.KEYDOWN:
                    if event.key == pygame.K_e:
                        eval_mode = not eval_mode
                        print(f"Switched to {'EVAL (argmax)' if eval_mode else 'TRAIN (PPO)'} mode.")
                    elif event.key == pygame.K_w:
                        self._watch_mode = True
                        return
                    elif event.key == pygame.K_r:
                        render = not render
                    elif event.key == pygame.K_v:
                        self.reward_visualizer.visible = not self.reward_visualizer.visible
                    elif event.key == pygame.K_s:
                        agent.save_models()
                        print("Saved PPO checkpoint.")

            # 2. BFS over moves & SRS rotations to find every reachable final placement (incl. hold, spins, tucks)
            placements = generate_placements(state)
            if not placements:
                if self.cleared_lines > best_lines:
                    best_lines = self.cleared_lines
                episode += 1
                self.reset_game()
                self.init_queue()
                self.current_time = 0
                state = self.update(fixed_dt=1.0 / 60.0, headless=True, training=True)
                prev_metrics = board_metrics(state["placed_blocks"])
                continue

            # 3. Score every resulting afterstate board & pick placement (argmax in eval, sample in train)
            cand_boards, cand_metas = encode_candidates(placements)
            state_board, state_meta = encode_critic_state(state, prev_metrics)
            action_idx, log_prob, value = agent.choose_placement(
                cand_boards, cand_metas, state_board, state_meta, greedy=eval_mode
            )
            chosen = placements[action_idx]

            # 4. Execute the chosen final placement and compute reward
            state = self.apply_placement(chosen)
            state["blocked_action"] = False
            state["is_spin"] = chosen.is_spin
            state["spin_shape"] = chosen.shape
            reward, prev_metrics = compute_reward(state, prev_metrics)

            tags = []
            if chosen.use_hold:
                tags.append("H")
            if chosen.is_spin:
                tags.append("SPIN")
            tag_str = f" ({','.join(tags)})" if tags else ""
            action_label = f"{chosen.shape} x{chosen.px} r{chosen.rot}{tag_str}"

            self.reward_visualizer.record_step(reward, action_label, prev_metrics, state["done"])
            if not eval_mode:
                agent.remember(
                    state_board, state_meta, cand_boards, cand_metas,
                    action_idx, log_prob, reward, value, float(state["done"]),
                )
                step += 1

            # 5. Reset immediately on game over (20% of training episodes start at high speed Lv 11-15)
            if state["done"]:
                if self.cleared_lines > best_lines:
                    best_lines = self.cleared_lines
                episode += 1
                self.reset_game()
                self.init_queue()
                if not eval_mode and random.random() < 0.20:
                    self.level = random.randint(10, len(gp.LEVEL_SPEED) - 1)
                self.current_time = 0
                state = self.update(fixed_dt=1.0 / 60.0, headless=True, training=True)
                prev_metrics = board_metrics(state["placed_blocks"])

            # 6. Rollout buffer full -> run Afterstate PPO update
            if not eval_mode and step == num_steps:
                next_state_board, next_state_meta = encode_critic_state(state, prev_metrics)
                agent.fit(next_state_board, next_state_meta)
                self.reward_visualizer.record_update()
                updates += 1
                if save_every > 0 and updates % save_every == 0:
                    agent.save_models()
                    print(
                        f"Saved PPO checkpoint | Upd: {agent.fit_calls} | Ep: {episode} "
                        f"| BestLines: {best_lines} | LR: {agent.current_actor_lr:.1e} | c2: {agent.c2:.4f}"
                    )
                step = 0

            # 7. Non-blocking visual refresh (redraws at ~render_fps without sleeping or slowing down training!)
            if render:
                now_ms = pygame.time.get_ticks()
                if now_ms - last_draw_ms >= draw_interval_ms:
                    last_draw_ms = now_ms
                    mode_tag = "EVAL (argmax)" if eval_mode else f"TRAIN {step}/{num_steps}"
                    pygame.display.set_caption(
                        f"Tetris PPO [{mode_tag}] | Ep: {episode} | Lines: {self.cleared_lines} (Best: {best_lines}) "
                        f"| LR: {agent.current_actor_lr:.1e} | c2: {agent.c2:.4f}"
                    )
                    self.draw()
                    pygame.display.flip()

    def watch_loop(self, agent, move_interval_ms: float = 85.0):
        """Watch the trained model play at regular human-like speed with real animations & full move/spin replay."""
        self.reward_visualizer.visible = False
        paused = False
        best_lines = 0
        pending_actions: list[Action] = []
        active_placement: Placement | None = None
        last_piece_id = None
        last_action_ms = 0.0
        speed_scale = 1.0  # Adjustable live with +/- or UP/DOWN

        state = self.update(fixed_dt=1.0 / 60.0, headless=False, training=True)

        while self.game.state == self.mode_state:
            for event in pygame.event.get():
                if event.type == pygame.QUIT:
                    self.set_state(GameStates.quitting)
                    return
                elif event.type == pygame.KEYDOWN:
                    if event.key == pygame.K_SPACE:
                        paused = not paused
                    elif event.key in (pygame.K_PLUS, pygame.K_EQUALS, pygame.K_KP_PLUS, pygame.K_UP):
                        speed_scale = min(4.0, round(speed_scale + 0.25, 2))
                    elif event.key in (pygame.K_MINUS, pygame.K_KP_MINUS, pygame.K_DOWN):
                        speed_scale = max(0.25, round(speed_scale - 0.25, 2))
                    elif event.key == pygame.K_r:
                        self.reset_game()
                        self.init_queue()
                        self.current_time = 0
                        pending_actions.clear()
                        active_placement = None
                        last_piece_id = None
                        state = self.update(fixed_dt=1.0 / 60.0, headless=False, training=True)
                    elif event.key == pygame.K_v:
                        self.reward_visualizer.visible = not self.reward_visualizer.visible
                    elif event.key == pygame.K_t:
                        self._watch_mode = False
                        return

            if not paused:
                # Plan a fresh greedy placement whenever a new controllable piece is ready
                if (
                    not self.animate_line_clear
                    and not pending_actions
                    and active_placement is None
                    and self.current_piece.state in (Tetrominos.falling, Tetrominos.locking)
                    and id(self.current_piece) != last_piece_id
                ):
                    placements = generate_placements(state)
                    if placements:
                        cand_boards, cand_metas = encode_candidates(placements)
                        state_board, state_meta = encode_critic_state(state)
                        action_idx, _, _ = agent.choose_placement(
                            cand_boards, cand_metas, state_board, state_meta, greedy=True
                        )
                        active_placement = placements[action_idx]
                        pending_actions = reconstruct_path(state["placed_blocks"], self.current_piece, active_placement)
                        last_piece_id = id(self.current_piece)
                        last_action_ms = self.current_time

                # Keep high-level gravity (Level 14-15 > 1 cell/frame) from dropping the piece mid-path
                if (pending_actions or active_placement is not None) and self.current_piece.state in (
                    Tetrominos.falling,
                    Tetrominos.locking,
                ):
                    self.current_piece.acc = -gp.LEVEL_SPEED[self.level]

                # Gently speed up AI move cadence at higher levels (feels natural like pro high-G play)
                level_boost = 1.0 + 0.08 * self.level
                step_delay = move_interval_ms / (speed_scale * level_boost)
                if not self.animate_line_clear and (self.current_time - last_action_ms) >= step_delay:
                    if pending_actions:
                        act = pending_actions.pop(0)
                        last_action_ms = self.current_time
                        if act == Action.HARD_DROP:
                            if active_placement is not None and active_placement.is_spin:
                                self.last_spin_kick = f"{active_placement.shape}-SPIN\n"
                            last_piece_id = id(self.current_piece)
                            self.apply_actions([Action.HARD_DROP], headless=False, instant_move=False)
                            active_placement = None
                        elif act == Action.HOLD:
                            self.apply_actions([Action.HOLD], headless=False, instant_move=True)
                            if self.current_piece.state in (Tetrominos.falling, Tetrominos.locking):
                                self.current_piece.acc = -gp.LEVEL_SPEED[self.level]
                        else:
                            self.apply_actions([act], headless=False, instant_move=True)
                    elif active_placement is not None and self.current_piece.state in (
                        Tetrominos.falling,
                        Tetrominos.locking,
                    ):
                        # Final lock after a tuck or spin sequence (not a straight hard drop)
                        if active_placement.is_spin:
                            self.last_spin_kick = f"{active_placement.shape}-SPIN\n"
                        last_piece_id = id(self.current_piece)
                        self.current_piece.animate = False
                        self.current_piece.reset_color()
                        self.current_piece.set_blocks(self.placed_blocks)
                        active_placement = None
                        last_action_ms = self.current_time

                state = self.update(fixed_dt=1.0 / 60.0, headless=False, training=True)
                # Prevent Level 14-15 instant spawn-frame gravity drop before the AI plans the new piece
                if (
                    state["piece_placed"]
                    and self.current_piece.state in (Tetrominos.falling, Tetrominos.locking)
                    and int(self.current_piece.pivot[1]) > gp.SPAWN_LOCATION[1]
                ):
                    self.current_piece.set_pos(gp.SPAWN_LOCATION)
                    self.current_piece.acc = 0

                if state["done"]:
                    if self.cleared_lines > best_lines:
                        best_lines = self.cleared_lines
                    print(f"[Watch] Game Over | Lines: {self.cleared_lines} | Score: {self.score} | Best: {best_lines}")
                    self.reset_game()
                    self.init_queue()
                    self.current_time = 0
                    pending_actions.clear()
                    active_placement = None
                    last_piece_id = None
                    state = self.update(fixed_dt=1.0 / 60.0, headless=False, training=True)

            status = "PAUSED" if paused else f"{speed_scale:.2f}x"
            pygame.display.set_caption(
                f"Tetris AI Watch [{status}] | Lines: {self.cleared_lines} (Best: {best_lines}) "
                f"| Score: {self.score} | +/-: Speed | Space: Pause | T: Train"
            )
            self.draw()
            pygame.display.flip()
            self.game.clock.tick(gp.FPS)

    def loop(self):
        self.music_paused = True
        self.timer.start_timer()
        # Start in Watch Mode if a compatible checkpoint was loaded, else start training the new model
        self._watch_mode = bool(getattr(self.game, "loaded_checkpoint", False))
        while self.game.state == self.mode_state:
            if self._watch_mode:
                self.watch_loop(self.game.agent)
            else:
                self.train_loop(self.game.agent)
        #     pygame.display.set_caption("Tetris FPS:" + str(round(self.game.clock.get_fps())))
        #     actions = self.get_input()
        #     self.apply_actions(actions)
        #     self.update(1.0/gp.FPS, headless=True)
        #     self.draw()
        #     pygame.display.flip()
        # self.timer.pause_timer()
