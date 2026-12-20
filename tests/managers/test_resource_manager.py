from __future__ import annotations

from pathlib import Path

import pytest
from sc2.position import Point2
from sc2.unit import Unit

from ares import AresBot
from ares.managers.resource_manager import ResourceManager

pytest_plugins = ("pytest_asyncio",)

MAPS: list[Path] = [
    map_path
    for map_path in (Path(__file__).parent.parent / "pickle_data").iterdir()
    if map_path.suffix == ".xz"
]


@pytest.mark.parametrize("bot", MAPS, indirect=True)
class TestResourceManager:
    scenarios = [(map_path.name, {"map_path": map_path}) for map_path in MAPS]

    def test_set_workers_per_gas(self, bot: AresBot, event_loop):
        """
        Dummy test for now
        """
        # arrange
        resource_manager: ResourceManager = bot.manager_hub.resource_manager
        num_per_gas: int = 3

        # act
        resource_manager.set_worker_per_gas(num_per_gas)

        # assert
        assert resource_manager.workers_per_gas == num_per_gas

    def test_available_minerals(self, bot: AresBot, event_loop):
        """
        We know ares only finds mfs at townhalls
        Since pickled data only has one townhall
        We know this should equal at least 8
        """
        # arrange
        resource_manager: ResourceManager = bot.manager_hub.resource_manager
        num_valid_min_fields: int = 8

        # act
        num_mfs: int = len(resource_manager.available_minerals)

        # assert
        assert num_valid_min_fields <= num_mfs

    def test_remove_worker_from_mineral(self, bot: AresBot, event_loop):
        """ """
        # arrange
        resource_manager: ResourceManager = bot.manager_hub.resource_manager
        num_workers_assigned: int = len(resource_manager.worker_to_mineral_patch_dict)
        for tag in resource_manager.worker_to_mineral_patch_dict:
            worker: Unit = bot.unit_tag_dict[tag]
            break

        # act
        resource_manager.remove_worker_from_mineral(worker.tag)

        # assert
        new_num_workers_assigned: int = len(
            resource_manager.worker_to_mineral_patch_dict
        )
        assert new_num_workers_assigned == num_workers_assigned - 1
        assert worker.tag not in resource_manager.worker_to_mineral_patch_dict
        assert worker.tag not in resource_manager.worker_tag_to_townhall_tag


def test_closest_points_between_rects():
    closest = ResourceManager._closest_points_between_rects
    # mineral above a townhall rect, overlapping on x: straight vertical leg
    assert closest(Point2((0.5, 6.0)), (1.0, 0.5), Point2((0.0, 0.0)), (2.5, 1.5)) == (
        Point2((0.5, 5.5)),
        Point2((0.5, 1.5)),
    )
    # mineral diagonal to the townhall: corner to corner
    assert closest(Point2((-6.5, 4.0)), (1.0, 0.5), Point2((0.0, 0.0)), (2.5, 1.5)) == (
        Point2((-5.5, 3.5)),
        Point2((-2.5, 1.5)),
    )


def test_footprint_mining_leg():
    # mineral straight above the townhall: the worker stands just outside the
    # mineral (radius + offset) and just outside the townhall's 3x5 part (radius).
    # Point2 equality allows a small float tolerance
    mineral_end, townhall_end = ResourceManager._footprint_mining_leg(
        Point2((0.5, 6.0)), Point2((0.0, 0.0))
    )
    assert mineral_end == Point2((0.5, 5.025))
    assert townhall_end == Point2((0.5, 2.875))
