from enum import IntEnum

class Action(IntEnum):
    NOOP = 0
    LEFT = 1
    RIGHT = 2
    SOFT_DROP = 3
    HARD_DROP = 4
    ROTATE_CW = 5
    ROTATE_CCW = 6
    ROTATE_180 = 7
    HOLD = 8
