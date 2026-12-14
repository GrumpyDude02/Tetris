import os
import torch
import torch.nn as nn

from AI.encoding import STATE_META_DIM


class Critic(nn.Module):
    """State-value CNN + metadata Critic: evaluates the current board state -> scalar V(s)."""

    def __init__(
        self,
        board_shape: tuple[int, int, int],
        meta_dim: int = STATE_META_DIM,
        chkpt_path: str = "ppo",
    ):
        super().__init__()
        in_channels, rows, cols = board_shape
        self.chkpt_path = os.path.join(chkpt_path, "critic.pt")

        self.conv = nn.Sequential(
            nn.Conv2d(in_channels, 64, kernel_size=6, padding=2),
            nn.ReLU(),
            nn.Conv2d(64, 64, kernel_size=6, padding=1),
            nn.ReLU(),
            nn.Conv2d(64, 32, kernel_size=3, stride=2, padding=1),
            nn.ReLU(),
            nn.Conv2d(32, 16, kernel_size=1),
            nn.ReLU(),
            nn.Flatten(),
        )

        with torch.no_grad():
            cnn_out_dim = self.conv(torch.zeros(1, in_channels, rows, cols)).shape[1]

        out_layer = nn.Linear(128, 1)
        nn.init.orthogonal_(out_layer.weight, gain=1.0)
        nn.init.constant_(out_layer.bias, 0.0)

        self.fc = nn.Sequential(
            nn.Linear(cnn_out_dim + meta_dim, 256),
            nn.LayerNorm(256),
            nn.ReLU(),
            nn.Linear(256, 128),
            nn.ReLU(),
            out_layer,
        )

    def save_checkpoint(self):
        os.makedirs(os.path.dirname(self.chkpt_path), exist_ok=True)
        cpu_state = {k: v.detach().cpu() for k, v in self.state_dict().items()}
        torch.save(cpu_state, self.chkpt_path)

    def load_checkpoint(self, device=None):
        state = torch.load(self.chkpt_path, map_location="cpu", weights_only=True)
        self.load_state_dict(state)
        if device is not None:
            self.to(device)

    def forward(self, board: torch.Tensor, meta: torch.Tensor) -> torch.Tensor:
        if board.dtype != torch.float32:
            board = board.float()
        board_feat = self.conv(board)
        combined = torch.cat([board_feat, meta], dim=1)
        return self.fc(combined)
