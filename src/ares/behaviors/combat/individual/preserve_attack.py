from __future__ import annotations

from dataclasses import dataclass, field
from math import isfinite
from typing import TYPE_CHECKING, ClassVar

from ares.behaviors.combat.individual.combat_individual_behavior import (
    CombatIndividualBehavior,
)

if TYPE_CHECKING:
    from sc2.unit import Unit

    from ares import AresBot
    from ares.managers.manager_mediator import ManagerMediator

_GAME_LOOPS_PER_SECOND = 16.0
_TARGET_GROUND_TYPES = (1, 3)  # sc2 TargetType.Ground, TargetType.Any
_TARGET_AIR_TYPES = (2, 3)  # sc2 TargetType.Air, TargetType.Any


def _weapon_period_loops(unit: Unit, target_flying: bool) -> float | None:
    """Return the minimum matching weapon period in game loops, if available.

    Defensively handles units/mocks lacking an iterable ``_weapons`` attribute
    and ignores non-numeric or non-positive weapon speeds. If multiple weapons
    match the target domain, the shortest positive period is returned so valid
    onset transitions are not falsely rejected.
    """
    weapons = getattr(unit, "_weapons", None)
    if weapons is None or isinstance(weapons, (str, bytes)):
        return None
    try:
        weapon_iter = iter(weapons)
    except TypeError:
        return None

    valid_types = _TARGET_AIR_TYPES if target_flying else _TARGET_GROUND_TYPES
    periods: list[float] = []
    for weapon in weapon_iter:
        w_type = getattr(weapon, "type", None)
        if not isinstance(w_type, int) or isinstance(w_type, bool):
            continue
        if w_type not in valid_types:
            continue
        speed = getattr(weapon, "speed", None)
        if not isinstance(speed, (int, float)) or isinstance(speed, bool):
            continue
        speed_f = float(speed)
        if isfinite(speed_f) and speed_f > 0.0:
            periods.append(speed_f * _GAME_LOOPS_PER_SECOND)
    return min(periods) if periods else None


def _is_attack_onset(
    prev_cd: float,
    cur_cd: float,
    gap: int,
    hold_loops: int,
    min_onset_cooldown: float | None = None,
) -> bool:
    """Return True if ``prev_cd -> cur_cd`` represents a real attack onset."""
    if cur_cd <= 0.0:
        return False
    if prev_cd == 0.0:
        return True

    # Positive-to-higher onset: previous residual cooldown must have been
    # reachable within the observation gap, and the jump must exceed step-scale
    # slow-debuff amplification and (when known) the weapon-period floor.
    if prev_cd > gap:
        return False
    min_floor = float(2 * gap)
    min_jump = float(max(hold_loops, 2 * gap))
    if cur_cd <= prev_cd or cur_cd <= min_floor or (cur_cd - prev_cd) < min_jump:
        return False
    return not (
        min_onset_cooldown is not None
        and isfinite(min_onset_cooldown)
        and min_onset_cooldown > 0.0
        and cur_cd < min_onset_cooldown
    )


@dataclass(frozen=True)
class _Observation:
    loop: int
    cooldown: float
    target_tag: int
    profile: tuple[int, bool, int]
    attack_order: bool
    until: int


@dataclass
class AttackCompletionGuard:
    """Track an observed cooldown onset, not the next-attack readiness.

    Own one instance per bot/match; call once per observation for each
    participating unit (or repeat safely within the same game loop without
    clobbering an active lock). No default weapon timing is assumed.
    """

    _observations: dict[int, _Observation] = field(default_factory=dict)
    _prev_observations: dict[int, _Observation] = field(default_factory=dict)
    _unobserved_positive_count: int = 0
    _unobserved_positive_tags: dict[int, int] = field(default_factory=dict)
    _last_unobserved_loop: dict[int, int] = field(default_factory=dict)

    @property
    def unobserved_positive_count(self) -> int:
        """Total unobserved positive samples (deduplicated per tag on latest loop)."""
        return self._unobserved_positive_count

    @property
    def unobserved_positive_tags(self) -> dict[int, int]:
        """Shallow copy mapping unit tag to unobserved positive sample count."""
        return dict(self._unobserved_positive_tags)

    def forget(self, tag: int) -> None:
        self._observations.pop(tag, None)
        self._prev_observations.pop(tag, None)
        self._unobserved_positive_tags.pop(tag, None)
        self._last_unobserved_loop.pop(tag, None)

    def forget_if_target(self, tag: int, target_tag: int) -> None:
        """Forget ``tag`` only if its current observation matches ``target_tag``."""
        curr = self._observations.get(tag)
        if curr is not None and curr.target_tag == target_tag:
            self.forget(tag)

    def prune(self, live_tags: set[int]) -> None:
        tracked_tags = (
            set(self._observations)
            | set(self._prev_observations)
            | set(self._unobserved_positive_tags)
            | set(self._last_unobserved_loop)
        )
        for tag in tracked_tags:
            if tag not in live_tags:
                self.forget(tag)

    def is_locked(self, tag: int, loop: int, target_tag: int | None = None) -> bool:
        """Read-only check whether ``tag`` holds an active lock covering ``loop``.

        Returns True iff the latest stored observation has ``attack_order=True``,
        satisfies ``curr.loop <= loop < curr.until``, and matches ``target_tag``
        when provided. Never mutates guard state.
        """
        curr = self._observations.get(tag)
        if curr is None or not curr.attack_order:
            return False
        if not (curr.loop <= loop < curr.until):
            return False
        return target_tag is None or curr.target_tag == target_tag

    def _record_unobserved_positive(self, tag: int, loop: int) -> None:
        if self._last_unobserved_loop.get(tag) == loop:
            return
        self._last_unobserved_loop[tag] = loop
        self._unobserved_positive_count += 1
        self._unobserved_positive_tags[tag] = (
            self._unobserved_positive_tags.get(tag, 0) + 1
        )

    @staticmethod
    def _evaluate_until(
        prev: _Observation | None,
        loop: int,
        cooldown: float,
        target_tag: int,
        profile: tuple[int, bool, int],
        attack_order: bool,
        hold_loops: int,
        max_gap: int,
        min_onset_cooldown: float | None,
    ) -> int:
        if prev is None or not attack_order:
            return loop
        gap = loop - prev.loop
        if not (0 < gap <= max_gap) or prev.profile != profile:
            return loop
        if prev.target_tag == target_tag and prev.attack_order and loop < prev.until:
            return prev.until
        if _is_attack_onset(
            prev.cooldown, cooldown, gap, hold_loops, min_onset_cooldown
        ):
            return loop + hold_loops
        return loop

    def observe(
        self,
        *,
        tag: int,
        loop: int,
        cooldown: float,
        target_tag: int,
        unit_type: int,
        target_flying: bool,
        attack_order: bool,
        hold_loops: int,
        max_gap: int,
        min_onset_cooldown: float | None = None,
    ) -> bool:
        if hold_loops <= 0 or max_gap <= 0 or not isfinite(cooldown) or cooldown < 0:
            self.forget(tag)
            return False

        cooldown_f = float(cooldown)
        profile = (unit_type, bool(target_flying), hold_loops)
        curr = self._observations.get(tag)

        # Same-loop evaluation: never overwrite or extend an active lock.
        if curr is not None and loop == curr.loop:
            if curr.attack_order and loop < curr.until:
                return (
                    curr.target_tag == target_tag
                    and curr.profile == profile
                    and attack_order
                )
            prev = self._prev_observations.get(tag)
            until = self._evaluate_until(
                prev,
                loop,
                cooldown_f,
                target_tag,
                profile,
                attack_order,
                hold_loops,
                max_gap,
                min_onset_cooldown,
            )
            if attack_order and loop < until:
                self._observations[tag] = _Observation(
                    loop, cooldown_f, target_tag, profile, attack_order, until
                )
                return True
            if attack_order and not curr.attack_order:
                self._observations[tag] = _Observation(
                    loop, cooldown_f, target_tag, profile, attack_order, loop
                )
            if (
                attack_order
                and cooldown_f > 0.0
                and until <= loop
                and (prev is None or (loop - prev.loop) > max_gap)
            ):
                self._record_unobserved_positive(tag, loop)
            return False

        # Time rewind (e.g., replay/reset reusing a guard): fail closed cleanly.
        if curr is not None and loop < curr.loop:
            self._prev_observations.pop(tag, None)
            self._last_unobserved_loop.pop(tag, None)
            self._observations[tag] = _Observation(
                loop, cooldown_f, target_tag, profile, attack_order, loop
            )
            return False

        # Forward observation loop.
        prev = curr
        if curr is not None:
            self._prev_observations[tag] = curr
        until = self._evaluate_until(
            prev,
            loop,
            cooldown_f,
            target_tag,
            profile,
            attack_order,
            hold_loops,
            max_gap,
            min_onset_cooldown,
        )
        self._observations[tag] = _Observation(
            loop, cooldown_f, target_tag, profile, attack_order, until
        )
        if (
            attack_order
            and cooldown_f > 0.0
            and until <= loop
            and (prev is None or (loop - prev.loop) > max_gap)
        ):
            self._record_unobserved_positive(tag, loop)
        return attack_order and loop < until


@dataclass
class PreserveAttack(CombatIndividualBehavior):
    """Opt-in no-command guard to place before ordinary stutter behaviors.

    A true result consumes this step without issuing a new order. Place
    emergency evasion above this behavior in a CombatManeuver, and place
    PreserveAttack before attack/stutter behaviors (enforced by
    ``CombatManeuver``). The caller must pass an empirically validated
    ``hold_loops`` for this weapon/target mode, retain one guard across frames,
    and keep the candidate target stable. This is not a universal
    attack-animation detector.
    """

    _has_preserve_attack: ClassVar[bool] = True

    unit: Unit
    target: Unit
    guard: AttackCompletionGuard
    hold_loops: int

    def _observe_impl(self, ai: AresBot) -> bool:
        unit, target = self.unit, self.target
        if bool(getattr(target, "is_memory", False)) or bool(
            getattr(target, "is_snapshot", False)
        ):
            self.guard.forget_if_target(unit.tag, target.tag)
            return False

        max_gap = ai.client.game_step
        target_flying = bool(target.is_flying)
        period_loops = _weapon_period_loops(unit, target_flying)
        min_onset_cooldown: float | None = None
        if period_loops is not None and max_gap > 0:
            min_onset_cooldown = max(
                float(self.hold_loops), 0.5 * period_loops - float(max_gap)
            )
        return self.guard.observe(
            tag=unit.tag,
            loop=ai.state.game_loop,
            cooldown=unit.weapon_cooldown,
            target_tag=target.tag,
            unit_type=unit.type_id.value,
            target_flying=target_flying,
            attack_order=bool(unit.is_attacking and unit.order_target == target.tag),
            hold_loops=self.hold_loops,
            max_gap=max_gap,
            min_onset_cooldown=min_onset_cooldown,
        )

    def observe_only(self, ai: AresBot) -> bool:
        """Observe unit/target state without requiring config or mediator."""
        return self._observe_impl(ai)

    def execute(self, ai: AresBot, config: dict, mediator: ManagerMediator) -> bool:
        return self._observe_impl(ai)
