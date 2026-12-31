from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from ares.behaviors.behavior import Behavior
from ares.behaviors.combat.individual.preserve_attack import PreserveAttack
from ares.managers.manager_mediator import ManagerMediator

if TYPE_CHECKING:
    from ares import AresBot
    from ares.behaviors.combat.group import CombatGroupBehavior
    from ares.behaviors.combat.individual import CombatIndividualBehavior


_ATTACK_BEHAVIOR_EXACT: frozenset[type] | None = None


def _get_attack_behavior_types() -> frozenset[type]:
    global _ATTACK_BEHAVIOR_EXACT
    cached = _ATTACK_BEHAVIOR_EXACT
    if cached is None:
        from ares.behaviors.combat.individual.a_move import AMove
        from ares.behaviors.combat.individual.attack_target import AttackTarget
        from ares.behaviors.combat.individual.shoot_and_move_to_target import (
            ShootAndMoveToTarget,
        )
        from ares.behaviors.combat.individual.shoot_target_in_range import (
            ShootTargetInRange,
        )
        from ares.behaviors.combat.individual.stutter_unit_back import StutterUnitBack
        from ares.behaviors.combat.individual.stutter_unit_forward import (
            StutterUnitForward,
        )

        cached = frozenset(
            (
                AMove,
                AttackTarget,
                ShootAndMoveToTarget,
                ShootTargetInRange,
                StutterUnitBack,
                StutterUnitForward,
            )
        )
        _ATTACK_BEHAVIOR_EXACT = cached
    return cached


@dataclass(init=False)
class CombatManeuver(Behavior):
    """Execute behaviors sequentially.

    Add behaviors

    Example:
    ```py
    from ares import AresBot
    from ares.behaviors.combat import CombatManeuver
    from ares.behaviors.combat.individual import (
        DropCargo,
        KeepUnitSafe,
        PathUnitToTarget,
        PickUpCargo,
    )

    class MyBot(AresBot):
        mine_drop_medivac_tag: int

        async def on_step(self, iteration):
            # Left out here, but `self.mine_drop_medivac_tag`
            # bookkeeping is up to the user
            medivac: Optional[Unit] = self.unit_tag_dict.get(
                self.mine_drop_medivac_tag, None
            )
            if not medivac:
                return

            air_grid: np.ndarray = self.mediator.get_air_grid

            # initiate a new CombatManeuver
            mine_drop: CombatManeuver = CombatManeuver()

            # then add behaviors in the order they should be executed
            # first priority is picking up units
            # (will return False if no cargo and move to next behavior)
            mine_drop.add(
                PickUpCargo(
                    unit=medivac,
                    grid=air_grid,
                    pickup_targets=mines_to_pickup
                )
            )

            # if there is cargo, path to target and drop them off
            if medivac.has_cargo:
                # path
                mine_drop.add(
                    PathUnitToTarget(
                        unit=medivac,
                        grid=air_grid,
                        target=self.enemy_start_locations[0],
                    )
                )
                # drop off the mines
                mine_drop.add(DropCargo(unit=medivac, target=medivac.position))

            # no cargo and no units to pick up, stay safe
            else:
                mine_drop.add(KeepUnitSafe(unit=medivac, grid=air_grid))

            # register the mine_drop behavior
            self.register_behavior(mine_drop)
    ```

    Attributes:
        micros: A list of behaviors that should be executed. Defaults to an empty list.

    """

    micros: list[Behavior] = field(default_factory=list)
    _has_preserve_attack = False

    def __init__(self, micros: list[Behavior] | None = None) -> None:
        if micros is None:
            self.micros = []
            return
        self.micros = micros
        for item in micros:
            if getattr(item, "_has_preserve_attack", False) is True:
                self._validate_order()
                self._has_preserve_attack = True
                return

    def __post_init__(self) -> None:
        for item in self.micros:
            if getattr(item, "_has_preserve_attack", False) is True:
                self._validate_order()
                self._has_preserve_attack = True
                return

    def _validate_order(self) -> None:
        attack_exact = _get_attack_behavior_types()
        seen: set[int] = {id(self)}
        seen_attack_by_tag: dict[int, str] = {}
        stack: list[Behavior] = list(reversed(self.micros))
        while stack:
            item = stack.pop()
            mro = type(item).__mro__
            if CombatManeuver in mro:
                item_id = id(item)
                if item_id in seen:
                    continue
                seen.add(item_id)
                nested_micros = getattr(item, "micros", None)
                if isinstance(nested_micros, list):
                    stack.extend(reversed(nested_micros))
            elif not attack_exact.isdisjoint(mro):
                u_tag = getattr(getattr(item, "unit", None), "tag", None)
                if isinstance(u_tag, int) and not isinstance(u_tag, bool):
                    seen_attack_by_tag.setdefault(u_tag, type(item).__name__)
            elif PreserveAttack in mro:
                pa_tag = getattr(getattr(item, "unit", None), "tag", None)
                if (
                    isinstance(pa_tag, int)
                    and not isinstance(pa_tag, bool)
                    and pa_tag in seen_attack_by_tag
                ):
                    prev_name = seen_attack_by_tag[pa_tag]
                    raise ValueError(
                        f"PreserveAttack for unit tag {pa_tag} must be placed before "
                        f"{prev_name} in CombatManeuver to avoid short-circuit "
                        "starvation; place emergency evasion behaviors before "
                        "PreserveAttack."
                    )

    def add(
        self,
        behavior: CombatIndividualBehavior | CombatGroupBehavior | CombatManeuver,
    ) -> None:
        """
        Note:
            Order validation uses an incremental ``_has_preserve_attack`` fast
            path. Mutating a child ``CombatManeuver`` or ``self.micros``
            directly after insertion is outside this contract; construct child
            maneuvers before adding them to a parent maneuver.

        Args:
            behavior: Add a new combat behavior to the current maneuver object.

        """
        if getattr(behavior, "_has_preserve_attack", False) is True:
            self.micros.append(behavior)
            try:
                self._validate_order()
            except BaseException:
                self.micros.pop()
                raise
            self._has_preserve_attack = True
        else:
            self.micros.append(behavior)

    def execute(self, ai: AresBot, config: dict, mediator: ManagerMediator) -> bool:
        return any(order.execute(ai, config, mediator) for order in self.micros)
