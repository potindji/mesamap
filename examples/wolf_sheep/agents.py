from __future__ import annotations

from typing import TYPE_CHECKING

import mesa
from mesa.discrete_space import CellAgent

from utils import random_energy

if TYPE_CHECKING:
    from model import WolfSheep


class Grass(CellAgent):
    """Regrows after being eaten."""

    def __init__(self, model: WolfSheep, cell, fully_grown: bool = True):
        super().__init__(model)
        self.cell = cell
        self.fully_grown = fully_grown
        self.countdown = 0

    def step(self) -> None:
        if not self.fully_grown:
            self.countdown -= 1
            if self.countdown <= 0:
                self.fully_grown = True


class Animal(mesa.Agent):
    """Base class for animals that move, eat and reproduce."""

    def __init__(self, model: WolfSheep, energy: float | None = None):
        super().__init__(model)
        self.energy = energy if energy is not None else random_energy()
        self.alive = True

    def move(self) -> None:
        neighbors = self.model.grid.get_neighborhood(self.pos)
        self.model.grid.move_agent(self, neighbors[0])
        self.energy -= 1

    def reproduce(self) -> "Animal":
        self.energy /= 2
        return self.__class__(self.model, self.energy)

    def die(self) -> None:
        self.alive = False
        self.model.remove(self)

    def step(self) -> None:
        self.move()
        if self.energy < 0:
            self.die()


class Sheep(Animal):
    def eat(self, grass: Grass) -> None:
        if grass.fully_grown:
            grass.fully_grown = False
            self.energy += self.model.sheep_gain

    def step(self) -> None:
        super().step()
        for g in self.model.grass_patches:
            self.eat(g)
        if self.model.random.random() < self.model.sheep_reproduce:
            self.reproduce()


class Wolf(Animal):
    def hunt(self, prey: Sheep) -> None:
        self.energy += self.model.wolf_gain
        prey.die()

    def step(self) -> None:
        super().step()
        for s in self.model.sheep:
            self.hunt(s)
