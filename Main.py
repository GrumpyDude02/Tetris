import Globals as gp
import GameMenus
from Primitives.Game import Game
from Editor import Editor
from GameStates import GameStates
import sys, pygame, json, os
from AI.agent import Agent
from AI.encoding import BOARD_CHANNELS, META_DIM
from Primitives.GameActions import Action


os.environ["SDL_VIDEO_CENTERED"] = "1"
ALLOW_PAUSE = False

class Main:
    class Settings:
        def __init__(self):
            try:
                with open("Settings.txt") as f:
                    data = json.load(f)
                    self.load_data(data)
            except FileNotFoundError:
                self.load_defaults()
            finally:
                self.offset = ((self.width - 12 * self.cell_size) // 2, (self.height - 24 * self.cell_size) // 2)

        def InitBorders(self):
            self.grid = []
            for i in range(0, gp.BOARD_Y_CELL_NUMBER - gp.BOARD_SHIFT):
                for j in range(gp.PLAYABLE_AREA_CELLS + gp.X_BORDER_OFFSET):
                    if j == 0 or j == gp.PLAYABLE_AREA_CELLS + gp.X_BORDER_OFFSET - 1:
                        self.grid.append(
                            pygame.Rect(j * self.cell_size, i * self.cell_size, self.cell_size - 1, self.cell_size - 1)
                        )
                    elif i == 0 or i == gp.BOARD_Y_CELL_NUMBER - gp.BOARD_SHIFT - 1:
                        self.grid.append(
                            pygame.Rect(j * self.cell_size, i * self.cell_size, self.cell_size - 1, self.cell_size - 1)
                        )

        def load_data(self, data):
            self.selected_res = data["SelectedResolution"]
            self.width = self.selected_res[0]
            self.height = self.selected_res[1]
            self.cell_size = data["CellSize"]
            self.font_size = data["FontSize"]
            self.board_width = data["BoardWidth"]
            self.board_height = data["BoardHeight"]
            self.fullscreen = data["FullScreen"]
            self.volume = data["SoundLevel"]
            self.play_sound = data["PlaySound"]
            self.InitBorders()

        def set_resolution(self, new_resolution):
            self.selected_res = max(new_resolution, (gp.MIN_WIDTH, gp.MIN_HEIGHT))
            self.width = self.selected_res[0]
            self.height = self.selected_res[1]
            scaling_factor = min((self.width / gp.BASE_RESOLUTION[0]) * 1.4, self.height / gp.BASE_RESOLUTION[1])
            self.cell_size = round(gp.BASE_CELL_SIZE * scaling_factor)
            self.font_size = round(gp.BASE_FONT_SIZE * scaling_factor)
            self.board_width = 12 * self.cell_size
            self.board_height = (gp.BOARD_Y_CELL_NUMBER - gp.BOARD_SHIFT) * self.cell_size
            self.offset = ((self.width - 12 * self.cell_size) // 2, (self.height - 24 * self.cell_size) // 2)
            self.InitBorders()
            self.save_settings()

        def load_defaults(self):
            self.selected_res = gp.BASE_RESOLUTION
            self.width = gp.BASE_RESOLUTION[0]
            self.height = gp.BASE_RESOLUTION[1]
            self.cell_size = gp.BASE_CELL_SIZE
            self.font_size = gp.BASE_FONT_SIZE
            self.board_height = (gp.BOARD_Y_CELL_NUMBER - gp.BOARD_SHIFT) * self.cell_size
            self.board_width = 12 * self.cell_size
            self.fullscreen = False
            self.volume = 0.5
            self.play_sound = True
            self.InitBorders()
            self.save_settings()

        def save_settings(self):
            with open("Settings.txt", "w") as f:
                data = {
                    "SelectedResolution": self.selected_res,
                    "CellSize": self.cell_size,
                    "FontSize": self.font_size,
                    "BoardWidth": self.board_width,
                    "BoardHeight": self.board_height,
                    "FullScreen": self.fullscreen,
                    "SoundLevel": self.volume,
                    "PlaySound": self.play_sound,
                }
                json.dump(data, f, indent=4)

    class Sound:
        def __init__(self, settings) -> None:
            pygame.mixer.init()
            self.settings = settings
            try:
                self.sounds = {
                    "hit": pygame.mixer.Sound("./Assets/Sounds/hit.mp3"),
                    "harddrop": pygame.mixer.Sound("./Assets/Sounds/harddrop.mp3"),
                    "hold": pygame.mixer.Sound("./Assets/Sounds/hold.ogg"),
                    "clear": pygame.mixer.Sound("./Assets/Sounds/erase1.wav"),
                    "clear1": pygame.mixer.Sound("./Assets/Sounds/erase2.wav"),
                    "clear2": pygame.mixer.Sound("./Assets/Sounds/erase3.wav"),
                    "clear3": pygame.mixer.Sound("./Assets/Sounds/erase4.wav"),
                    "locking": pygame.mixer.Sound("./Assets/Sounds/lock.wav"),
                    "rotate": pygame.mixer.Sound("./Assets/Sounds/rotate.wav"),
                    "gameover": pygame.mixer.Sound("./Assets/Sounds/topout.ogg"),
                }
                self.set_volume(self.settings.volume)
            except FileNotFoundError as e:
                print(e)
                print("Failed to load sounds, path for sounds not found")
                self.sounds = None
                self.settings.play_sound = False

        def set_volume(self, volume):
            self.settings.volume = volume
            for value in self.sounds.values():
                if value is not None:
                    value.set_volume(self.settings.volume)
            self.sounds["harddrop"].set_volume(self.settings.volume * 0.5)

        def play(self, sound_name):
            if self.settings.play_sound is False:
                return
            ref = self.sounds.get(sound_name)
            if ref is None:
                return
            ref.fadeout(500)
            ref.play(fade_ms=50)

    def __init__(self, vsync_active: bool = False) -> None:
        self.settings = Main.Settings()
        self.sound = Main.Sound(self.settings)
        self.editor = Editor(self.settings, (gp.EDITOR_BOARD_X, 0.04))
        self.update_windows_style()
        pygame.init()
        bit_depth = pygame.display.mode_ok((self.settings.width, self.settings.height), self.window_style, 32)
        self.screen = pygame.display.set_mode(
            (self.settings.width, self.settings.height), self.window_style | pygame.HWSURFACE, bit_depth, vsync=vsync_active
        )
        pygame.display.set_caption("Tetris")
        self.main_font = pygame.font.Font("Assets/Font/OpenSans-ExtraBold.ttf", self.settings.font_size)
        self.clock = pygame.time.Clock()
        self.state = GameStates.classic_settings
        self.last_played = None
        self.pending_state = None
        self.previous_state_for_settings = None
        self.shared_bg = GameMenus.Background(self.settings)
        self.transition_surface = pygame.Surface((self.settings.width, self.settings.height), pygame.HWACCEL)
        self.transition_surface.fill(gp.BLACK)
        self.alpha = 255
        self.transition_surface.set_alpha(self.alpha)
        self.init_ai_stuff()

    def init_ai_stuff(self):
        self.data = {
                    "Mode": Game.Classic,
                    "Shape": "All",
                    "Grid": None,
                    "Level": 1,
                    "LockSpeed": False,
                        }
        self.agent = Agent(
            actions=len(Action),
            board_shape=(BOARD_CHANNELS, gp.BOARD_Y_CELL_NUMBER, gp.PLAYABLE_AREA_CELLS),
            meta_dim=META_DIM,
            # Auto-scales: 4096 steps (bs=256) on CUDA GPU; 2048 steps (bs=128) on CPU
            actor_lr=3e-5,
            critic_lr=3e-4,
            epoch=4,
            l_clip=0.15,
            c2=0.002,
            target_kl=0.015,
            kl_ref_coef=0.08,
            critic_warmup_updates=5,
        )
        self.loaded_checkpoint = self.agent.load_models()
        if self.loaded_checkpoint:
            print("Loaded PPO checkpoint from ppo/")



    def set_state(self, new_state, pending_state: str = None, last_played_mode=None):
        """last_state used for when pausing the game"""
        if pending_state:
            self.pending_state = pending_state
        if last_played_mode:
            self.last_played = last_played_mode
        self.state = new_state

    def start_game(self):
        self.Game = Game(self, GameStates.game)

        self.GameOver = GameMenus.GameOver(self, GameStates.game_over)

        self.ClassicSettings = GameMenus.ClassicSettings(self, GameStates.classic_settings, self.shared_bg)

        self.loop()

    def update_windows_style(self):
        flag = 0
        if self.settings.fullscreen:
            flag = pygame.FULLSCREEN | pygame.SCALED
        else:
            flag = pygame.RESIZABLE
        self.window_style = flag

    def resize(self):
        self.update_windows_style()
        self.transition_surface = pygame.Surface((self.settings.width, self.settings.height), pygame.HWACCEL)
        self.main_font = pygame.font.Font("Assets/Font/OpenSans-ExtraBold.ttf", self.settings.font_size)
        bit_depth = pygame.display.mode_ok((self.settings.width, self.settings.height), self.window_style, 32)
        self.screen = pygame.display.set_mode(
            (self.settings.width, self.settings.height), self.window_style | pygame.HWSURFACE, depth=bit_depth
        )
        self.editor.resize()
        self.GameOver.resize()
        self.ClassicSettings.resize()

        self.Game.resize()

    def loop(self):
        while self.state != GameStates.quitting:
            if self.state is GameStates.game:
                try:
                    self.Game.loop()
                except:
                    self.Game.init_mode(self.data)

            elif self.state == GameStates.classic_settings:
                #self.data = self.ClassicSettings.loop()
                self.Game.init_mode(self.data)
                self.set_state(GameStates.game)

            elif self.state == GameStates.resetting:
                self.Game.reset_game()
                self.Game.init_mode(self.data)
                self.set_state(GameStates.game)

            elif self.state == GameStates.game_over:
                self.set_state(GameStates.resetting)

            elif self.state == GameStates.changing_res:
                self.resize()
                self.set_state(self.pending_state)

            else:
                print("Failed to enter", self.state)
                break
        self.settings.save_settings()
        sys.exit()


if __name__ == "__main__":
    Main().start_game()
