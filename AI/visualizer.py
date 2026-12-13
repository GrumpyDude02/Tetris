from collections import deque
import pygame


class RewardVisualizer:
    """Real-time Pygame HUD panel showing step reward deltas and episode return evolution."""

    def __init__(self, max_step_history: int = 120, max_episode_history: int = 400, ma_window: int = 20):
        self.step_rewards = deque(maxlen=max_step_history)
        self.episode_returns = deque(maxlen=max_episode_history)
        self.ma_window = ma_window

        self.current_ep_return = 0.0
        self.last_step_reward = 0.0
        self.best_ep_return = float("-inf")
        self.episodes = 0
        self.updates = 0
        self.last_action = "-"
        self.last_holes = 0
        self.last_height_dev = 0.0
        self.visible = True

        self._font_cache: dict[int, pygame.font.Font] = {}

    def _get_font(self, size: int) -> pygame.font.Font:
        size = max(10, size)
        font = self._font_cache.get(size)
        if font is None:
            font = pygame.font.SysFont("consolas", size, bold=True)
            self._font_cache[size] = font
        return font

    def record_step(self, reward: float, action_name: str, metrics: tuple, done: bool) -> None:
        self.last_step_reward = float(reward)
        self.current_ep_return += self.last_step_reward
        self.step_rewards.append(self.last_step_reward)
        self.last_action = action_name
        if metrics:
            self.last_holes = int(metrics[0])
            self.last_height_dev = float(metrics[4])

        if done:
            self.episodes += 1
            self.episode_returns.append(self.current_ep_return)
            if self.current_ep_return > self.best_ep_return:
                self.best_ep_return = self.current_ep_return
            self.current_ep_return = 0.0

    def record_update(self) -> None:
        self.updates += 1

    def _moving_average(self, values: list[float]) -> list[float]:
        out = []
        running = 0.0
        w = self.ma_window
        for i, v in enumerate(values):
            running += v
            if i >= w:
                running -= values[i - w]
            out.append(running / min(i + 1, w))
        return out

    def draw(self, surface: pygame.Surface, rect: pygame.Rect) -> None:
        if not self.visible or rect.width < 110 or rect.height < 180:
            return

        # Semi-transparent dark panel background
        panel = pygame.Surface((rect.width, rect.height), pygame.SRCALPHA)
        panel.fill((12, 16, 26, 210))
        pygame.draw.rect(panel, (70, 82, 110), panel.get_rect(), 1, border_radius=6)

        pad = max(8, rect.width // 22)
        title_font = self._get_font(min(16, max(11, rect.width // 17)))
        small_font = self._get_font(min(13, max(10, rect.width // 21)))
        line_h = small_font.get_linesize() + 2

        y = pad
        # Header
        header = title_font.render("REWARD MONITOR", True, (220, 232, 255))
        panel.blit(header, (pad, y))
        y += header.get_height() + 6

        # Live stats block
        avg_recent = (
            sum(list(self.episode_returns)[-self.ma_window :]) / min(len(self.episode_returns), self.ma_window)
            if self.episode_returns
            else 0.0
        )
        best_str = f"{self.best_ep_return:+.1f}" if self.best_ep_return > float("-inf") else "--"
        step_color = (90, 235, 140) if self.last_step_reward >= 0 else (245, 95, 95)
        ep_color = (90, 235, 140) if self.current_ep_return >= 0 else (245, 170, 95)

        stats = [
            (f"Step R : {self.last_step_reward:+.3f}", step_color),
            (f"Ep R   : {self.current_ep_return:+.2f}", ep_color),
            (f"Avg{self.ma_window:<2d}  : {avg_recent:+.2f}", (255, 205, 85)),
            (f"Best   : {best_str}", (120, 210, 255)),
            (f"Ep/Upd : {self.episodes} / {self.updates}", (185, 195, 215)),
            (f"Holes  : {self.last_holes}  Dev:{self.last_height_dev:.1f}", (185, 195, 215)),
            (f"Act    : {self.last_action}", (185, 195, 215)),
        ]
        for text, color in stats:
            panel.blit(small_font.render(text, True, color), (pad, y))
            y += line_h

        y += 6
        remaining_h = rect.height - y - pad
        if remaining_h < 90:
            surface.blit(panel, rect.topleft)
            return

        chart_gap = 10
        chart_w = rect.width - 2 * pad
        chart1_h = int((remaining_h - chart_gap) * 0.44)
        chart2_h = remaining_h - chart_gap - chart1_h

        # Chart 1: Recent Step Reward Changes (bar chart around zero)
        self._draw_step_chart(
            panel,
            pygame.Rect(pad, y, chart_w, chart1_h),
            small_font,
        )
        y += chart1_h + chart_gap

        # Chart 2: Episode Return Evolution (raw + moving average)
        self._draw_episode_chart(
            panel,
            pygame.Rect(pad, y, chart_w, chart2_h),
            small_font,
        )

        surface.blit(panel, rect.topleft)

    def _draw_step_chart(self, panel: pygame.Surface, rect: pygame.Rect, font: pygame.font.Font) -> None:
        pygame.draw.rect(panel, (20, 26, 40), rect, border_radius=4)
        pygame.draw.rect(panel, (55, 65, 90), rect, 1, border_radius=4)

        label = font.render("Step Reward Delta", True, (175, 190, 220))
        panel.blit(label, (rect.x + 6, rect.y + 4))

        inner_top = rect.y + label.get_height() + 6
        inner_bottom = rect.bottom - 6
        inner_h = max(10, inner_bottom - inner_top)
        inner_left = rect.x + 6
        inner_w = max(10, rect.width - 12)

        vals = list(self.step_rewards)
        if not vals:
            return

        max_abs = max(0.5, max(abs(v) for v in vals))
        zero_y = inner_top + inner_h // 2
        pygame.draw.line(panel, (80, 90, 115), (inner_left, zero_y), (inner_left + inner_w, zero_y), 1)

        n = len(vals)
        bar_step = inner_w / max(1, self.step_rewards.maxlen)
        bar_w = max(1, int(bar_step))
        start_x = inner_left + inner_w - n * bar_step

        for i, v in enumerate(vals):
            bx = int(start_x + i * bar_step)
            bh = int((v / max_abs) * (inner_h * 0.48))
            if bh >= 0:
                color = (75, 220, 130)
                pygame.draw.rect(panel, color, pygame.Rect(bx, zero_y - max(1, bh), bar_w, max(1, bh)))
            else:
                color = (235, 85, 85)
                pygame.draw.rect(panel, color, pygame.Rect(bx, zero_y, bar_w, max(1, -bh)))

        scale_txt = font.render(f"±{max_abs:.1f}", True, (130, 145, 170))
        panel.blit(scale_txt, (rect.right - scale_txt.get_width() - 6, rect.y + 4))

    def _draw_episode_chart(self, panel: pygame.Surface, rect: pygame.Rect, font: pygame.font.Font) -> None:
        pygame.draw.rect(panel, (20, 26, 40), rect, border_radius=4)
        pygame.draw.rect(panel, (55, 65, 90), rect, 1, border_radius=4)

        label = font.render("Episode Evolution", True, (175, 190, 220))
        panel.blit(label, (rect.x + 6, rect.y + 4))

        inner_top = rect.y + label.get_height() + 8
        inner_bottom = rect.bottom - 16
        inner_h = max(10, inner_bottom - inner_top)
        inner_left = rect.x + 6
        inner_w = max(10, rect.width - 12)

        vals = list(self.episode_returns)
        if len(vals) < 2:
            waiting = font.render("Waiting for episodes...", True, (125, 135, 160))
            panel.blit(waiting, (inner_left, inner_top + inner_h // 2 - waiting.get_height() // 2))
            return

        ma = self._moving_average(vals)
        lo = min(min(vals), 0.0)
        hi = max(max(vals), 1.0)
        span = max(1e-5, hi - lo)

        def to_xy(idx: int, val: float) -> tuple[int, int]:
            px = inner_left + int((idx / (len(vals) - 1)) * inner_w)
            py = inner_bottom - int(((val - lo) / span) * inner_h)
            return px, py

        # Zero reference line
        if lo <= 0.0 <= hi:
            _, zy = to_xy(0, 0.0)
            pygame.draw.line(panel, (75, 85, 110), (inner_left, zy), (inner_left + inner_w, zy), 1)

        # Raw episode returns (muted cyan-blue)
        raw_pts = [to_xy(i, v) for i, v in enumerate(vals)]
        pygame.draw.lines(panel, (70, 145, 200), False, raw_pts, 1)

        # Moving average trend (bright gold)
        ma_pts = [to_xy(i, v) for i, v in enumerate(ma)]
        pygame.draw.lines(panel, (255, 205, 80), False, ma_pts, 2)

        # Min / Max axis annotations
        hi_txt = font.render(f"{hi:+.1f}", True, (130, 145, 170))
        lo_txt = font.render(f"{lo:+.1f}", True, (130, 145, 170))
        panel.blit(hi_txt, (rect.right - hi_txt.get_width() - 6, rect.y + 4))
        panel.blit(lo_txt, (rect.right - lo_txt.get_width() - 6, rect.bottom - lo_txt.get_height() - 2))
