import mesa

from agents import Grass, Sheep, Wolf
from utils import wrap


class WolfSheep(mesa.Model):
    """Predator-prey model on a grid."""

    def __init__(self, width=20, height=20, n_sheep=100, n_wolves=25,
                 sheep_gain=4, wolf_gain=20, sheep_reproduce=0.04, seed=None):
        super().__init__(seed=seed)
        self.width = width
        self.height = height
        self.sheep_gain = sheep_gain
        self.wolf_gain = wolf_gain
        self.sheep_reproduce = sheep_reproduce
        self.grid = mesa.space.MultiGrid(width, height, torus=True)
        self.sheep: list[Sheep] = [Sheep(self) for _ in range(n_sheep)]
        self.wolves: list[Wolf] = [Wolf(self) for _ in range(n_wolves)]
        self.grass_patches = [Grass(self, (x, y)) for x in range(width) for y in range(height)]
        self.datacollector = mesa.DataCollector(
            {"Sheep": lambda m: len(m.sheep), "Wolves": lambda m: len(m.wolves)})

    def remove(self, agent) -> None:
        agent.remove()

    def step(self) -> None:
        self.agents.shuffle_do("step")
        self.datacollector.collect(self)
        wrap((0, 0), self.width, self.height)
