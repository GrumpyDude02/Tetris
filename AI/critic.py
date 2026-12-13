import os
import torch
import torch.nn as nn

from AI.encoding import CRITIC_EXTRA_DIM


class Critic(nn.Module):
    """Asymmetric Critic: visual CNN + metadata + training-only board metrics -> scalar V(s)."""

    def __init__(
        self,
        board_shape: tuple[int, int, int],
        meta_dim: int = 74,
        extra_dim: int = CRITIC_EXTRA_DIM,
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

        out_layer = nn.Linear(81, 1)
        nn.init.orthogonal_(out_layer.weight, gain=1.0)
        nn.init.constant_(out_layer.bias, 0.0)

        self.fc = nn.Sequential(
                    nn.Linear(cnn_out_dim + meta_dim + extra_dim, 256),
                    nn.LayerNorm(256),
                    nn.ReLU(),
                    nn.Linear(256, 128),
                    nn.ReLU(),
                    nn.Linear(128, 81),
                    nn.ReLU(),
                    out_layer,
                )

    def save_checkpoint(self):
        os.makedirs(os.path.dirname(self.chkpt_path), exist_ok=True)
        torch.save(self.state_dict(), self.chkpt_path)

    def load_checkpoint(self, device=None):
        self.load_state_dict(torch.load(self.chkpt_path, map_location=device, weights_only=True))

    def forward(self, board: torch.Tensor, meta: torch.Tensor, extra: torch.Tensor) -> torch.Tensor:
        board_feat = self.conv(board)
        combined = torch.cat([board_feat, meta, extra], dim=1)
        return self.fc(combined)
