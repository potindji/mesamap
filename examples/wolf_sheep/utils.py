"""Helpers shared by the model."""
import random


def random_energy(low: int = 5, high: int = 20) -> int:
    return random.randint(low, high)


def wrap(pos: tuple, width: int, height: int) -> tuple:
    return pos[0] % width, pos[1] % height
