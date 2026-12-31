import dataclasses
import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock, patch

import numpy as np

from ares.behaviors.combat.combat_maneuver import CombatManeuver
from ares.behaviors.combat.individual import (
    AMove,
    AttackCompletionGuard,
    AttackTarget,
    PreserveAttack,
    ShootAndMoveToTarget,
    ShootTargetInRange,
    StutterUnitBack,
    StutterUnitForward,
)
from ares.behaviors.combat.individual.combat_individual_behavior import (
    CombatIndividualBehavior,
)


class _DummyEvasion(CombatIndividualBehavior):
    def __init__(self, unit, result=False):
        self.unit = unit
        self.result = result

    def execute(self, ai, config, mediator) -> bool:
        return self.result


def _make_unit(
    *,
    tag=1,
    unit_type=126,
    cooldown=0.0,
    is_attacking=True,
    order_target=10,
    weapons=None,
):
    unit = Mock(
        tag=tag,
        weapon_cooldown=cooldown,
        is_attacking=is_attacking,
        order_target=order_target,
    )
    unit.type_id = SimpleNamespace(value=unit_type)
    if weapons is not None:
        unit._weapons = weapons
    return unit


def _make_target(*, tag=10, is_memory=False, is_snapshot=False, is_flying=False):
    return SimpleNamespace(
        tag=tag,
        is_memory=is_memory,
        is_snapshot=is_snapshot,
        is_flying=is_flying,
    )


def _make_ai(loop, game_step=1):
    return SimpleNamespace(
        state=SimpleNamespace(game_loop=loop),
        client=SimpleNamespace(game_step=game_step),
    )


class TestAttackCompletionGuard(unittest.TestCase):
    def setUp(self):
        self.guard = AttackCompletionGuard()

    def step(self, loop, cooldown, **overrides):
        args = {
            "tag": 1,
            "loop": loop,
            "cooldown": cooldown,
            "target_tag": 10,
            "unit_type": 126,
            "target_flying": False,
            "attack_order": True,
            "hold_loops": 4,
            "max_gap": 1,
        }
        args.update(overrides)
        return self.guard.observe(**args)

    # --- Original R1 tests ---

    def test_four_loop_window_and_no_slide(self):
        self.assertFalse(self.step(9, 0))
        self.assertTrue(self.step(10, 14))
        self.assertTrue(self.step(10, 14))
        for loop in range(11, 14):
            self.assertTrue(self.step(loop, 24 - loop))
        self.assertFalse(self.step(14, 10))
        self.assertFalse(self.step(15, 9))
        self.assertEqual(self.guard.unobserved_positive_count, 0)

    def test_step_two(self):
        self.assertFalse(self.step(8, 0, max_gap=2))
        self.assertTrue(self.step(10, 13, max_gap=2))
        self.assertTrue(self.step(12, 11, max_gap=2))
        self.assertFalse(self.step(14, 9, max_gap=2))

    def test_first_positive_is_not_onset(self):
        self.assertFalse(self.step(10, 14))
        self.assertFalse(self.step(11, 13))

    def test_skipped_observation(self):
        self.step(8, 0)
        self.assertFalse(self.step(10, 14))

    def test_cancel_and_switch(self):
        self.step(9, 0)
        self.assertTrue(self.step(10, 14))
        self.assertFalse(self.step(11, 13, attack_order=False))
        self.assertFalse(self.step(12, 12))
        self.assertFalse(self.step(13, 11, target_tag=20))

    def test_separate_units_and_modes(self):
        self.step(9, 0)
        self.assertTrue(self.step(10, 14))
        self.assertFalse(self.step(10, 14, tag=2))
        self.assertFalse(self.step(11, 13, target_flying=True))

    def test_invalid_cooldown_and_zero_hold(self):
        self.step(9, 0)
        self.assertFalse(self.step(10, -1))
        self.assertFalse(self.step(11, 14, hold_loops=0))
        self.assertFalse(self.step(12, float("nan")))

    def test_prune_and_new_match(self):
        self.step(9, 0)
        self.assertTrue(self.step(10, 14))
        self.guard.prune(set())
        self.assertFalse(self.step(11, 13))

    def test_idle_before_onset_is_allowed(self):
        self.step(9, 0, attack_order=False)
        self.assertTrue(self.step(10, 14))

    def test_behavior_returns_true_without_command(self):
        unit = _make_unit(tag=1, unit_type=126, cooldown=0.0, order_target=10)
        target = _make_target(tag=10)
        ai = _make_ai(9, game_step=1)
        behavior = PreserveAttack(unit, target, self.guard, 4)
        self.assertFalse(behavior.execute(ai, {}, None))
        ai.state.game_loop = 10
        unit.weapon_cooldown = 14.0
        self.assertTrue(behavior.execute(ai, {}, None))
        unit.move.assert_not_called()
        unit.attack.assert_not_called()
        unit.stop.assert_not_called()

    # --- P0-1: pos_to_higher onset & slow-debuff rejection ---

    def test_p2h_zealot_and_reaper_step1_and_step2(self):
        # Zealot step=2: 0.1147 -> 20.0942 (speed=1.199951, hold=4)
        g_z = AttackCompletionGuard()
        u_z = _make_unit(
            tag=10,
            unit_type=73,
            cooldown=0.1147,
            order_target=20,
            weapons=[SimpleNamespace(type=1, speed=1.199951)],
        )
        t_z = _make_target(tag=20)
        pa_z = PreserveAttack(u_z, t_z, g_z, 4)
        self.assertFalse(pa_z.execute(_make_ai(10, game_step=2), {}, None))
        u_z.weapon_cooldown = 20.0942
        self.assertTrue(pa_z.execute(_make_ai(12, game_step=2), {}, None))
        u_z.weapon_cooldown = 18.0942
        self.assertTrue(pa_z.execute(_make_ai(14, game_step=2), {}, None))
        u_z.weapon_cooldown = 16.0942
        self.assertFalse(pa_z.execute(_make_ai(16, game_step=2), {}, None))

        # Reaper step=2: 0.2114 -> 18.0469 and 1.7942 -> 18.2993 (speed=1.100098, hold=1)
        for prev_cd, cur_cd in [(0.2114, 18.0469), (1.7942, 18.2993)]:
            g_r = AttackCompletionGuard()
            u_r = _make_unit(
                tag=11,
                unit_type=49,
                cooldown=prev_cd,
                is_attacking=False,
                order_target=None,
                weapons=[SimpleNamespace(type=1, speed=1.100098)],
            )
            t_r = _make_target(tag=21)
            pa_r = PreserveAttack(u_r, t_r, g_r, 1)
            self.assertFalse(pa_r.execute(_make_ai(20, game_step=2), {}, None))
            u_r.weapon_cooldown = cur_cd
            u_r.is_attacking = True
            u_r.order_target = 21
            self.assertTrue(pa_r.execute(_make_ai(22, game_step=2), {}, None))
            u_r.weapon_cooldown = cur_cd - 2.0
            self.assertFalse(pa_r.execute(_make_ai(24, game_step=2), {}, None))

        # Step=1 p2h onset with prev.attack_order=False -> cur.attack_order=True
        g_s1 = AttackCompletionGuard()
        self.assertFalse(
            g_s1.observe(
                tag=12,
                loop=9,
                cooldown=0.4,
                target_tag=22,
                unit_type=49,
                target_flying=False,
                attack_order=False,
                hold_loops=2,
                max_gap=1,
            )
        )
        self.assertTrue(
            g_s1.observe(
                tag=12,
                loop=10,
                cooldown=17.5,
                target_tag=22,
                unit_type=49,
                target_flying=False,
                attack_order=True,
                hold_loops=2,
                max_gap=1,
            )
        )

    def test_p2h_rejects_non_attack_cooldown_increases(self):
        cases = [
            # (label, prev_cd, cur_cd, gap, hold_loops, min_onset_cooldown)
            ("time_warp_mid_cd_gap1", 8.0, 16.0, 1, 4, None),
            ("time_warp_mid_cd_gap2", 8.0, 16.0, 2, 4, None),
            ("near_expiry_2x_slow_gap2", 1.8, 3.6, 2, 1, None),
            ("near_expiry_2x_slow_gap1", 0.9, 1.8, 1, 1, None),
            ("near_expiry_3x_slow_gap2", 1.9, 5.7, 2, 1, None),
            ("float_bump", 0.05, 0.5, 1, 1, None),
            ("weapon_period_floor_zealot_gap1", 0.5, 6.5, 1, 4, 8.5996),
            ("weapon_period_floor_zealot_gap2", 0.5, 6.5, 2, 4, 7.5996),
        ]
        for label, prev_cd, cur_cd, gap, hold_loops, floor in cases:
            with self.subTest(label=label):
                g = AttackCompletionGuard()
                self.assertFalse(
                    g.observe(
                        tag=1,
                        loop=10,
                        cooldown=prev_cd,
                        target_tag=10,
                        unit_type=73,
                        target_flying=False,
                        attack_order=True,
                        hold_loops=hold_loops,
                        max_gap=gap,
                        min_onset_cooldown=floor,
                    )
                )
                self.assertFalse(
                    g.observe(
                        tag=1,
                        loop=10 + gap,
                        cooldown=cur_cd,
                        target_tag=10,
                        unit_type=73,
                        target_flying=False,
                        attack_order=True,
                        hold_loops=hold_loops,
                        max_gap=gap,
                        min_onset_cooldown=floor,
                    )
                )

    def test_weapon_period_floor_via_preserve_attack_and_mock_without_weapons(self):
        # Zealot with real _weapons rejects 0.5 -> 6.5
        g = AttackCompletionGuard()
        u = _make_unit(
            tag=1,
            unit_type=73,
            cooldown=0.5,
            weapons=[SimpleNamespace(type=1, speed=1.19995)],
        )
        t = _make_target(tag=10)
        pa = PreserveAttack(u, t, g, 4)
        self.assertFalse(pa.execute(_make_ai(10, game_step=2), {}, None))
        u.weapon_cooldown = 6.5
        self.assertFalse(pa.execute(_make_ai(12, game_step=2), {}, None))

        # Mock without _weapons must not raise TypeError
        g_mock = AttackCompletionGuard()
        u_mock = _make_unit(tag=2, unit_type=73, cooldown=0.5, weapons=None)
        pa_mock = PreserveAttack(u_mock, t, g_mock, 4)
        self.assertFalse(pa_mock.execute(_make_ai(10, game_step=2), {}, None))
        u_mock.weapon_cooldown = 19.0
        self.assertTrue(pa_mock.execute(_make_ai(12, game_step=2), {}, None))

    def test_weapon_type_matching_and_multiple_weapons(self):
        # Air target ignores ground weapon (type=1), picks air weapon (type=2)
        g = AttackCompletionGuard()
        u = _make_unit(
            tag=3,
            unit_type=52,  # Thor-like
            cooldown=0.5,
            order_target=30,
            weapons=[
                SimpleNamespace(type=1, speed=1.280029),  # ground 20.48 -> floor ~8.24
                SimpleNamespace(type=2, speed=3.0),  # air 48.0 -> floor 22.0
            ],
        )
        t_air = _make_target(tag=30, is_flying=True)
        pa = PreserveAttack(u, t_air, g, 7)
        self.assertFalse(pa.execute(_make_ai(10, game_step=2), {}, None))
        u.weapon_cooldown = 15.0  # above ground floor, below air floor
        self.assertFalse(pa.execute(_make_ai(12, game_step=2), {}, None))
        u.weapon_cooldown = 0.5
        self.assertFalse(pa.execute(_make_ai(14, game_step=2), {}, None))
        u.weapon_cooldown = 25.0  # above air floor (22.0) -> accepted
        self.assertTrue(pa.execute(_make_ai(16, game_step=2), {}, None))

        # Multiple matching weapons use minimum positive period (conservative)
        g2 = AttackCompletionGuard()
        u2 = _make_unit(
            tag=4,
            unit_type=126,
            cooldown=0.5,
            order_target=31,
            weapons=[
                SimpleNamespace(type=3, speed=2.0),  # 32 -> floor 15
                SimpleNamespace(type=1, speed=1.0),  # 16 -> floor 7
                SimpleNamespace(type=1, speed=True),  # ignored bool
                SimpleNamespace(type=True, speed=0.1),  # ignored bool type
            ],
        )
        t_gnd = _make_target(tag=31, is_flying=False)
        pa2 = PreserveAttack(u2, t_gnd, g2, 4)
        self.assertFalse(pa2.execute(_make_ai(10, game_step=1), {}, None))
        u2.weapon_cooldown = 10.0  # >= 7, < 15 -> accepted via min period
        self.assertTrue(pa2.execute(_make_ai(11, game_step=1), {}, None))

    # --- P0-2: same-loop duplicates, cross-target protection, next-loop switch ---

    def test_same_loop_aba_and_clobber_resistance(self):
        # [A, B, A] on onset loop
        self.assertFalse(self.step(9, 0.0, target_tag=10))
        self.assertTrue(self.step(10, 14.0, target_tag=10))
        self.assertFalse(self.step(10, 14.0, target_tag=20))
        self.assertTrue(self.step(10, 14.0, target_tag=10))
        self.assertTrue(self.step(11, 13.0, target_tag=10))

        # a2: changed cooldown on same loop does not clobber or extend
        g2 = AttackCompletionGuard()
        self.assertFalse(
            g2.observe(
                tag=1,
                loop=9,
                cooldown=0.0,
                target_tag=10,
                unit_type=126,
                target_flying=False,
                attack_order=True,
                hold_loops=4,
                max_gap=1,
            )
        )
        self.assertTrue(
            g2.observe(
                tag=1,
                loop=10,
                cooldown=14.0,
                target_tag=10,
                unit_type=126,
                target_flying=False,
                attack_order=True,
                hold_loops=4,
                max_gap=1,
            )
        )
        self.assertTrue(
            g2.observe(
                tag=1,
                loop=10,
                cooldown=13.5,
                target_tag=10,
                unit_type=126,
                target_flying=False,
                attack_order=True,
                hold_loops=4,
                max_gap=1,
            )
        )
        self.assertTrue(
            g2.observe(
                tag=1,
                loop=11,
                cooldown=13.0,
                target_tag=10,
                unit_type=126,
                target_flying=False,
                attack_order=True,
                hold_loops=4,
                max_gap=1,
            )
        )
        self.assertFalse(
            g2.observe(
                tag=1,
                loop=14,
                cooldown=10.0,
                target_tag=10,
                unit_type=126,
                target_flying=False,
                attack_order=True,
                hold_loops=4,
                max_gap=1,
            )
        )

        # a3: flipped attack_order on same loop does not clobber
        g3 = AttackCompletionGuard()
        g3.observe(
            tag=1,
            loop=9,
            cooldown=0.0,
            target_tag=10,
            unit_type=126,
            target_flying=False,
            attack_order=True,
            hold_loops=4,
            max_gap=1,
        )
        self.assertTrue(
            g3.observe(
                tag=1,
                loop=10,
                cooldown=14.0,
                target_tag=10,
                unit_type=126,
                target_flying=False,
                attack_order=True,
                hold_loops=4,
                max_gap=1,
            )
        )
        self.assertFalse(
            g3.observe(
                tag=1,
                loop=10,
                cooldown=14.0,
                target_tag=10,
                unit_type=126,
                target_flying=False,
                attack_order=False,
                hold_loops=4,
                max_gap=1,
            )
        )
        self.assertTrue(
            g3.observe(
                tag=1,
                loop=10,
                cooldown=14.0,
                target_tag=10,
                unit_type=126,
                target_flying=False,
                attack_order=True,
                hold_loops=4,
                max_gap=1,
            )
        )
        self.assertTrue(
            g3.observe(
                tag=1,
                loop=11,
                cooldown=13.0,
                target_tag=10,
                unit_type=126,
                target_flying=False,
                attack_order=True,
                hold_loops=4,
                max_gap=1,
            )
        )

    def test_same_loop_reverse_ba_onset_and_mid_lock(self):
        # Onset loop reverse [B(attack_order=False), A(attack_order=True)]
        g1 = AttackCompletionGuard()
        self.assertFalse(
            g1.observe(
                tag=1,
                loop=9,
                cooldown=0.0,
                target_tag=10,
                unit_type=126,
                target_flying=False,
                attack_order=True,
                hold_loops=4,
                max_gap=1,
            )
        )
        self.assertFalse(
            g1.observe(
                tag=1,
                loop=10,
                cooldown=14.0,
                target_tag=20,
                unit_type=126,
                target_flying=False,
                attack_order=False,
                hold_loops=4,
                max_gap=1,
            )
        )
        self.assertTrue(
            g1.observe(
                tag=1,
                loop=10,
                cooldown=14.0,
                target_tag=10,
                unit_type=126,
                target_flying=False,
                attack_order=True,
                hold_loops=4,
                max_gap=1,
            )
        )
        self.assertTrue(
            g1.observe(
                tag=1,
                loop=11,
                cooldown=13.0,
                target_tag=10,
                unit_type=126,
                target_flying=False,
                attack_order=True,
                hold_loops=4,
                max_gap=1,
            )
        )

        # Mid-lock reverse [B(attack_order=False), A(attack_order=True)]
        self.assertFalse(
            g1.observe(
                tag=1,
                loop=12,
                cooldown=12.0,
                target_tag=20,
                unit_type=126,
                target_flying=False,
                attack_order=False,
                hold_loops=4,
                max_gap=1,
            )
        )
        self.assertTrue(
            g1.observe(
                tag=1,
                loop=12,
                cooldown=12.0,
                target_tag=10,
                unit_type=126,
                target_flying=False,
                attack_order=True,
                hold_loops=4,
                max_gap=1,
            )
        )
        self.assertTrue(
            g1.observe(
                tag=1,
                loop=13,
                cooldown=11.0,
                target_tag=10,
                unit_type=126,
                target_flying=False,
                attack_order=True,
                hold_loops=4,
                max_gap=1,
            )
        )
        self.assertFalse(
            g1.observe(
                tag=1,
                loop=14,
                cooldown=10.0,
                target_tag=10,
                unit_type=126,
                target_flying=False,
                attack_order=True,
                hold_loops=4,
                max_gap=1,
            )
        )

    def test_next_loop_target_switch_releases_lock(self):
        self.assertFalse(self.step(9, 0.0, target_tag=10))
        self.assertTrue(self.step(10, 14.0, target_tag=10))
        self.assertFalse(self.step(11, 13.0, target_tag=20))
        self.assertFalse(self.step(12, 12.0, target_tag=10))

    # --- P0-3: CombatManeuver structural guard & starvation counter ---

    def test_combat_maneuver_rejects_attack_before_preserve_attack(self):
        unit = _make_unit(tag=1)
        target = _make_target(tag=10)
        pa = PreserveAttack(unit, target, self.guard, 4)

        bad_behaviors = [
            ("ShootTargetInRange", ShootTargetInRange(unit, [target])),
            ("StutterUnitBack", StutterUnitBack(unit, target)),
            ("StutterUnitForward", StutterUnitForward(unit, target)),
            ("AttackTarget", AttackTarget(unit, target)),
            ("AMove", AMove(unit, target)),
            (
                "ShootAndMoveToTarget",
                ShootAndMoveToTarget(
                    unit, [target], target=target, grid=np.zeros((2, 2))
                ),
            ),
        ]
        for label, atk in bad_behaviors:
            with self.subTest(behavior=label):
                cm = CombatManeuver()
                cm.add(atk)
                with self.assertRaises(ValueError) as ctx:
                    cm.add(pa)
                self.assertIn("must be placed before", str(ctx.exception))
                self.assertEqual(len(cm.micros), 1)

                with self.assertRaises(ValueError):
                    CombatManeuver(micros=[atk, pa])

                with self.assertRaises(ValueError):
                    CombatManeuver(
                        micros=[
                            CombatManeuver(micros=[atk]),
                            CombatManeuver(micros=[pa]),
                        ]
                    )

                outer = CombatManeuver()
                outer.add(CombatManeuver(micros=[atk]))
                with self.assertRaises(ValueError):
                    outer.add(CombatManeuver(micros=[pa]))
                self.assertEqual(len(outer.micros), 1)

    def test_combat_maneuver_valid_orders_and_unrelated_tags(self):
        u1 = _make_unit(tag=1)
        u2 = _make_unit(tag=2)
        target = _make_target(tag=10)

        # Emergency retreat before PreserveAttack before shoot/stutter is allowed
        cm = CombatManeuver()
        cm.add(_DummyEvasion(u1, result=False))
        cm.add(PreserveAttack(u1, target, self.guard, 4))
        cm.add(ShootTargetInRange(u1, [target]))
        cm.add(StutterUnitBack(u1, target))
        self.assertEqual(len(cm.micros), 4)

        # Different unit tag before PreserveAttack is allowed
        cm_diff = CombatManeuver()
        cm_diff.add(ShootTargetInRange(u2, [target]))
        cm_diff.add(PreserveAttack(u1, target, self.guard, 4))
        self.assertEqual(len(cm_diff.micros), 2)

        # Maneuvers without PreserveAttack are unaffected
        cm_plain = CombatManeuver(
            micros=[ShootTargetInRange(u1, [target]), StutterUnitBack(u1, target)]
        )
        self.assertEqual(len(cm_plain.micros), 2)

    def test_unobserved_positive_counter_and_deduplication(self):
        # First observation already positive -> counted once for (tag=1, loop=10)
        self.assertFalse(self.step(10, 14.0, tag=1))
        self.assertFalse(self.step(10, 14.0, tag=1))  # duplicate same loop ignored
        self.assertEqual(self.guard.unobserved_positive_count, 1)
        self.assertEqual(self.guard.unobserved_positive_tags, {1: 1})

        # Contiguous frame is not counted again
        self.assertFalse(self.step(11, 13.0, tag=1))
        self.assertEqual(self.guard.unobserved_positive_count, 1)

        # Skipped frame (gap > max_gap) increments once
        self.assertFalse(self.step(13, 11.0, tag=1))
        self.assertEqual(self.guard.unobserved_positive_count, 2)
        self.assertEqual(self.guard.unobserved_positive_tags, {1: 2})

        # Returned dict is a shallow copy
        copy_tags = self.guard.unobserved_positive_tags
        copy_tags[999] = 42
        self.assertNotIn(999, self.guard.unobserved_positive_tags)

        # Normal onset flow does not increment counter
        self.assertFalse(self.step(9, 0.0, tag=2))
        self.assertTrue(self.step(10, 14.0, tag=2))
        self.assertEqual(self.guard.unobserved_positive_count, 2)

        # prune/forget clean tag entries and counted loops
        self.guard.forget(1)
        self.assertNotIn(1, self.guard.unobserved_positive_tags)
        self.assertNotIn(1, self.guard._prev_observations)
        self.assertNotIn(1, self.guard._last_unobserved_loop)

    # --- observe_only, is_locked, GAP-01, boundary cases ---

    def test_observe_only_idempotent_with_execute(self):
        unit = _make_unit(tag=1, unit_type=126, cooldown=0.0, order_target=10)
        target = _make_target(tag=10)
        pa = PreserveAttack(unit, target, self.guard, 4)

        ai = _make_ai(9, game_step=1)
        self.assertFalse(pa.observe_only(ai))
        self.assertFalse(pa.execute(ai, {}, None))

        ai.state.game_loop = 10
        unit.weapon_cooldown = 14.0
        self.assertTrue(pa.observe_only(ai))
        self.assertTrue(pa.execute(ai, {}, None))
        self.assertTrue(self.guard.is_locked(1, 13, target_tag=10))
        self.assertFalse(self.guard.is_locked(1, 14, target_tag=10))

        unit.move.assert_not_called()
        unit.attack.assert_not_called()
        unit.stop.assert_not_called()

    def test_is_locked_is_read_only(self):
        self.assertFalse(self.guard.is_locked(1, 10))
        self.step(9, 0.0, target_tag=10)
        self.step(10, 14.0, target_tag=10)
        snapshot_obs = dict(self.guard._observations)
        snapshot_prev = dict(self.guard._prev_observations)

        self.assertTrue(self.guard.is_locked(1, 10))
        self.assertTrue(self.guard.is_locked(1, 13, target_tag=10))
        self.assertFalse(self.guard.is_locked(1, 13, target_tag=20))
        self.assertFalse(self.guard.is_locked(1, 9, target_tag=10))
        self.assertFalse(self.guard.is_locked(1, 14, target_tag=10))

        self.assertEqual(self.guard._observations, snapshot_obs)
        self.assertEqual(self.guard._prev_observations, snapshot_prev)

    def test_gap01_is_snapshot_python_and_numpy_bool_and_forget_if_target(self):
        for flag_name, flag_val in [
            ("is_snapshot", True),
            ("is_snapshot", np.bool_(True)),
            ("is_memory", True),
            ("is_memory", np.bool_(True)),
        ]:
            with self.subTest(flag=flag_name, value_type=type(flag_val).__name__):
                g = AttackCompletionGuard()
                u = _make_unit(tag=1, unit_type=126, cooldown=0.0, order_target=10)
                t = _make_target(tag=10, **{flag_name: flag_val})
                pa = PreserveAttack(u, t, g, 4)
                self.assertFalse(pa.execute(_make_ai(9), {}, None))
                u.weapon_cooldown = 14.0
                self.assertFalse(pa.execute(_make_ai(10), {}, None))
                u.move.assert_not_called()
                u.attack.assert_not_called()
                u.stop.assert_not_called()

        # forget_if_target preserves lock on live target A when probing snapshot B
        g = AttackCompletionGuard()
        u = _make_unit(tag=1, unit_type=126, cooldown=0.0, order_target=10)
        t_a = _make_target(tag=10)
        t_b_snap = _make_target(tag=20, is_snapshot=np.bool_(True))
        pa_a = PreserveAttack(u, t_a, g, 4)
        pa_b = PreserveAttack(u, t_b_snap, g, 4)
        self.assertFalse(pa_a.execute(_make_ai(9), {}, None))
        u.weapon_cooldown = 14.0
        self.assertTrue(pa_a.execute(_make_ai(10), {}, None))
        self.assertFalse(pa_b.execute(_make_ai(10), {}, None))
        self.assertTrue(g.is_locked(1, 10, target_tag=10))
        u.weapon_cooldown = 13.0
        self.assertTrue(pa_a.execute(_make_ai(11), {}, None))

        # When locked target A itself becomes a snapshot, lock is cleared
        t_a.is_snapshot = np.bool_(True)
        u.weapon_cooldown = 12.0
        self.assertFalse(pa_a.execute(_make_ai(12), {}, None))
        self.assertFalse(g.is_locked(1, 12, target_tag=10))

    def test_boundaries_sentry_nan_inf_rewind_and_step2_quantization(self):
        # Sentry -1, NaN, +inf, -inf, hold_loops<=0, max_gap<=0 fail closed
        bad_cases: list[dict[str, float | int]] = [
            {"cooldown": -1.0},
            {"cooldown": float("nan")},
            {"cooldown": float("inf")},
            {"cooldown": float("-inf")},
            {"hold_loops": 0},
            {"hold_loops": -2},
            {"max_gap": 0},
            {"max_gap": -1},
        ]
        for bad_kwargs in bad_cases:
            with self.subTest(bad=bad_kwargs):
                g = AttackCompletionGuard()
                g.observe(
                    tag=1,
                    loop=9,
                    cooldown=0.0,
                    target_tag=10,
                    unit_type=126,
                    target_flying=False,
                    attack_order=True,
                    hold_loops=4,
                    max_gap=1,
                )
                self.assertTrue(
                    g.observe(
                        tag=1,
                        loop=10,
                        cooldown=14.0,
                        target_tag=10,
                        unit_type=126,
                        target_flying=False,
                        attack_order=True,
                        hold_loops=4,
                        max_gap=1,
                    )
                )
                kwargs: dict[str, int | float | bool] = {
                    "tag": 1,
                    "loop": 11,
                    "cooldown": 13.0,
                    "target_tag": 10,
                    "unit_type": 126,
                    "target_flying": False,
                    "attack_order": True,
                    "hold_loops": 4,
                    "max_gap": 1,
                }
                kwargs.update(bad_kwargs)
                self.assertFalse(g.observe(**kwargs))
                self.assertFalse(g.is_locked(1, 11))
                self.assertNotIn(1, g._observations)
                self.assertNotIn(1, g._prev_observations)

        # Time rewind clears previous state and fails closed
        g_rw = AttackCompletionGuard()
        g_rw.observe(
            tag=1,
            loop=99,
            cooldown=0.0,
            target_tag=10,
            unit_type=126,
            target_flying=False,
            attack_order=True,
            hold_loops=4,
            max_gap=1,
        )
        self.assertTrue(
            g_rw.observe(
                tag=1,
                loop=100,
                cooldown=14.0,
                target_tag=10,
                unit_type=126,
                target_flying=False,
                attack_order=True,
                hold_loops=4,
                max_gap=1,
            )
        )
        self.assertFalse(
            g_rw.observe(
                tag=1,
                loop=10,
                cooldown=13.0,
                target_tag=10,
                unit_type=126,
                target_flying=False,
                attack_order=True,
                hold_loops=4,
                max_gap=1,
            )
        )
        self.assertNotIn(1, g_rw._prev_observations)

        # game_step=2 ceiling quantization for hold_loops=1..4
        for hl, expected_held in [
            (1, [10]),
            (2, [10]),
            (3, [10, 12]),
            (4, [10, 12]),
        ]:
            with self.subTest(hold_loops=hl):
                gq = AttackCompletionGuard()
                gq.observe(
                    tag=1,
                    loop=8,
                    cooldown=0.0,
                    target_tag=10,
                    unit_type=126,
                    target_flying=False,
                    attack_order=True,
                    hold_loops=hl,
                    max_gap=2,
                )
                held = [
                    lp
                    for lp in [10, 12, 14]
                    if gq.observe(
                        tag=1,
                        loop=lp,
                        cooldown=float(24 - lp),
                        target_tag=10,
                        unit_type=126,
                        target_flying=False,
                        attack_order=True,
                        hold_loops=hl,
                        max_gap=2,
                    )
                ]
                self.assertEqual(held, expected_held)

        # prune cleans all internal tables for dead tags
        gp = AttackCompletionGuard()
        gp.observe(
            tag=1,
            loop=10,
            cooldown=14.0,
            target_tag=10,
            unit_type=126,
            target_flying=False,
            attack_order=True,
            hold_loops=4,
            max_gap=1,
        )
        gp.observe(
            tag=2,
            loop=9,
            cooldown=0.0,
            target_tag=10,
            unit_type=126,
            target_flying=False,
            attack_order=True,
            hold_loops=4,
            max_gap=1,
        )
        gp.observe(
            tag=2,
            loop=10,
            cooldown=14.0,
            target_tag=10,
            unit_type=126,
            target_flying=False,
            attack_order=True,
            hold_loops=4,
            max_gap=1,
        )
        gp.prune({2})
        self.assertNotIn(1, gp._observations)
        self.assertNotIn(1, gp._prev_observations)
        self.assertNotIn(1, gp._unobserved_positive_tags)
        self.assertNotIn(1, gp._last_unobserved_loop)
        self.assertTrue(gp.is_locked(2, 11, target_tag=10))

    # --- R3: cycle guard, _has_preserve_attack fast-path, _last_unobserved_loop ---

    def test_combat_maneuver_cycle_guard_no_recursion_error(self):
        u1 = _make_unit(tag=1)
        target = _make_target(tag=10)
        pa = PreserveAttack(u1, target, self.guard, 4)
        atk = ShootTargetInRange(u1, [target])

        # Self-cycle with valid PreserveAttack
        cm_pa = CombatManeuver()
        cm_pa.add(pa)
        cm_pa.add(cm_pa)
        self.assertTrue(cm_pa._has_preserve_attack)

        # Self-cycle with attack before PreserveAttack fails closed with rollback
        cm_atk = CombatManeuver()
        cm_atk.add(atk)
        cm_atk.add(cm_atk)
        self.assertFalse(cm_atk._has_preserve_attack)
        with self.assertRaises(ValueError):
            cm_atk.add(pa)
        self.assertEqual(len(cm_atk.micros), 2)
        self.assertFalse(cm_atk._has_preserve_attack)

        # Mutual cycle without attack
        a = CombatManeuver()
        b = CombatManeuver()
        a.add(b)
        b.add(a)
        a.add(pa)
        self.assertTrue(a._has_preserve_attack)

        # Mutual cycle with attack before PreserveAttack raises ValueError
        c = CombatManeuver()
        d = CombatManeuver()
        c.add(atk)
        d.add(c)
        c.add(d)
        with self.assertRaises(ValueError):
            c.add(pa)
        self.assertEqual(len(c.micros), 2)
        self.assertFalse(c._has_preserve_attack)

        # Direct self-cycle containing [atk, pa] validated explicitly
        cm_direct = CombatManeuver()
        cm_direct.micros.extend([atk, pa, cm_direct])
        with self.assertRaises(ValueError):
            cm_direct._validate_order()

    def test_has_preserve_attack_fast_path_and_rollback(self):
        u1 = _make_unit(tag=1)
        u2 = _make_unit(tag=2)
        target = _make_target(tag=10)
        atk1 = ShootTargetInRange(u1, [target])
        atk2 = StutterUnitBack(u2, target)
        pa1 = PreserveAttack(u1, target, self.guard, 4)
        pa2 = PreserveAttack(u2, target, self.guard, 4)

        # Non-opted-in construction and add never invoke _validate_order
        with patch.object(
            CombatManeuver,
            "_validate_order",
            side_effect=AssertionError("must not run"),
        ):
            empty = CombatManeuver()
            self.assertFalse(empty._has_preserve_attack)
            empty.add(atk1)
            empty.add(CombatManeuver(micros=[atk2]))
            self.assertFalse(empty._has_preserve_attack)

            plain = CombatManeuver(micros=[atk1, atk2])
            self.assertFalse(plain._has_preserve_attack)

        # Direct rejected add restores _has_preserve_attack to False
        cm = CombatManeuver(micros=[atk1])
        self.assertFalse(cm._has_preserve_attack)
        with self.assertRaises(ValueError):
            cm.add(pa1)
        self.assertEqual(len(cm.micros), 1)
        self.assertFalse(cm._has_preserve_attack)

        # Nested rejected add restores _has_preserve_attack to False
        child_pa = CombatManeuver(micros=[pa1])
        self.assertTrue(child_pa._has_preserve_attack)
        with self.assertRaises(ValueError):
            cm.add(child_pa)
        self.assertEqual(len(cm.micros), 1)
        self.assertFalse(cm._has_preserve_attack)

        # Rejected add when maneuver already holds a valid PreserveAttack preserves True
        cm_ok = CombatManeuver()
        cm_ok.add(pa1)
        cm_ok.add(atk2)
        self.assertTrue(cm_ok._has_preserve_attack)
        with self.assertRaises(ValueError):
            cm_ok.add(pa2)
        self.assertEqual(len(cm_ok.micros), 2)
        self.assertTrue(cm_ok._has_preserve_attack)

    def test_last_unobserved_loop_bounded_memory_and_cleanup(self):
        # 500 starved events for one tag keep O(live_units) dict size == 1
        for i in range(500):
            loop = 10 + i * 5
            self.assertFalse(self.step(loop, 14.0, tag=7, max_gap=1))
            # Same-loop duplicate is still deduplicated
            self.assertFalse(self.step(loop, 14.0, tag=7, max_gap=1))
        self.assertEqual(self.guard.unobserved_positive_count, 500)
        self.assertEqual(self.guard.unobserved_positive_tags, {7: 500})
        self.assertEqual(len(self.guard._last_unobserved_loop), 1)
        self.assertEqual(self.guard._last_unobserved_loop[7], 10 + 499 * 5)

        # Add a second live tag, then forget tag 7 -> tag 8 remains intact
        self.assertFalse(self.step(20, 14.0, tag=8, max_gap=1))
        self.guard.forget(7)
        self.assertNotIn(7, self.guard._last_unobserved_loop)
        self.assertNotIn(7, self.guard._unobserved_positive_tags)
        self.assertEqual(self.guard._last_unobserved_loop, {8: 20})

        # Time rewind clears _last_unobserved_loop for that tag and fails closed
        self.assertFalse(self.step(5, 14.0, tag=8, max_gap=1))
        self.assertNotIn(8, self.guard._last_unobserved_loop)
        # Re-observing loop 20 after rewind (gap=15 > max_gap=1) records cleanly
        count_before = self.guard.unobserved_positive_count
        self.assertFalse(self.step(20, 14.0, tag=8, max_gap=1))
        self.assertEqual(self.guard.unobserved_positive_count, count_before + 1)
        self.assertEqual(self.guard._last_unobserved_loop, {8: 20})

        # prune removes dead tags from _last_unobserved_loop while preserving live ones
        self.assertFalse(self.step(30, 14.0, tag=9, max_gap=1))
        self.guard.prune({9})
        self.assertEqual(self.guard._last_unobserved_loop, {9: 30})


class TestCombatManeuverR4Regressions(unittest.TestCase):
    def setUp(self):
        self.guard = AttackCompletionGuard()

    def test_preserve_attack_subclasses_plain_and_dataclass(self):
        class PlainPreserveAttackSub(PreserveAttack):
            pass

        @dataclasses.dataclass
        class DataclassPreserveAttackSub(PreserveAttack):
            note: str = "sub"

        unit = _make_unit(tag=1)
        target = _make_target(tag=10)
        atk = ShootTargetInRange(unit, [target])
        self.assertEqual(
            [f.name for f in dataclasses.fields(PreserveAttack)],
            ["unit", "target", "guard", "hold_loops"],
        )

        pa_variants: list[tuple[str, PreserveAttack]] = [
            ("plain_subclass", PlainPreserveAttackSub(unit, target, self.guard, 4)),
            (
                "dataclass_subclass",
                DataclassPreserveAttackSub(unit, target, self.guard, 4, note="x"),
            ),
        ]
        for label, pa_sub in pa_variants:
            with self.subTest(kind=label):
                self.assertIs(pa_sub._has_preserve_attack, True)
                self.assertNotIn("_has_preserve_attack", pa_sub.__dict__)

                cm_ok = CombatManeuver(micros=[pa_sub, atk])
                self.assertIs(cm_ok._has_preserve_attack, True)

                cm_add_ok = CombatManeuver()
                cm_add_ok.add(pa_sub)
                cm_add_ok.add(atk)
                self.assertIs(cm_add_ok._has_preserve_attack, True)

                with self.assertRaises(ValueError):
                    CombatManeuver(micros=[atk, pa_sub])

                cm_add_bad = CombatManeuver(micros=[atk])
                with self.assertRaises(ValueError):
                    cm_add_bad.add(pa_sub)
                self.assertEqual(len(cm_add_bad.micros), 1)
                self.assertIs(cm_add_bad._has_preserve_attack, False)

                with self.assertRaises(ValueError):
                    CombatManeuver(
                        micros=[
                            CombatManeuver(micros=[atk]),
                            CombatManeuver(micros=[pa_sub]),
                        ]
                    )

    def test_combat_maneuver_subclasses_plain_dataclass_custom_init_and_nested(self):
        class PlainCMSub(CombatManeuver):
            pass

        @dataclasses.dataclass
        class DataclassCMSub(CombatManeuver):
            label: str = "x"

        @dataclasses.dataclass
        class DataclassPASub(PreserveAttack):
            note: str = "pa"

        class CustomInitSuperCM(CombatManeuver):
            def __init__(self, items, tag="custom"):
                self.tag = tag
                super().__init__(items)

        class CustomInitNoSuperCM(CombatManeuver):
            def __init__(self, items):
                self.micros = list(items)

        unit = _make_unit(tag=1)
        target = _make_target(tag=10)
        atk = ShootTargetInRange(unit, [target])
        pa = PreserveAttack(unit, target, self.guard, 4)
        pa_sub = DataclassPASub(unit, target, self.guard, 4)

        # Plain subclass
        plain_ok = PlainCMSub(micros=[pa, atk])
        self.assertIs(plain_ok._has_preserve_attack, True)
        with self.assertRaises(ValueError):
            PlainCMSub(micros=[atk, pa])

        # @dataclass subclass calls __post_init__ instead of super().__init__
        dc_empty = DataclassCMSub(label="empty")
        self.assertIs(dc_empty._has_preserve_attack, False)
        self.assertNotIn("_has_preserve_attack", dc_empty.__dict__)

        dc_no_pa = DataclassCMSub(micros=[atk], label="no_pa")
        self.assertIs(dc_no_pa._has_preserve_attack, False)
        self.assertNotIn("_has_preserve_attack", dc_no_pa.__dict__)

        dc_ok = DataclassCMSub(micros=[pa, atk], label="ok")
        self.assertIs(dc_ok._has_preserve_attack, True)
        self.assertIn("_has_preserve_attack", dc_ok.__dict__)

        with self.assertRaises(ValueError):
            DataclassCMSub(micros=[atk, pa], label="bad")
        with self.assertRaises(ValueError):
            DataclassCMSub(micros=[atk, pa_sub], label="bad_sub")

        dc_add = DataclassCMSub(micros=[atk], label="add")
        with self.assertRaises(ValueError):
            dc_add.add(pa)
        self.assertEqual(len(dc_add.micros), 1)
        self.assertIs(dc_add._has_preserve_attack, False)
        self.assertNotIn("_has_preserve_attack", dc_add.__dict__)

        # Custom __init__ calling super()
        cust_ok = CustomInitSuperCM([pa, atk])
        self.assertIs(cust_ok._has_preserve_attack, True)
        with self.assertRaises(ValueError):
            CustomInitSuperCM([atk, pa])

        # Custom __init__ not calling super() still participates in validation
        cust_no_super = CustomInitNoSuperCM([atk])
        with self.assertRaises(ValueError):
            cust_no_super.add(pa)
        self.assertEqual(len(cust_no_super.micros), 1)
        self.assertIs(cust_no_super._has_preserve_attack, False)

        # Nested combinations of subclasses
        nested_bad = [
            PlainCMSub(micros=[DataclassCMSub(micros=[atk])]),
            CustomInitSuperCM([PlainCMSub(micros=[pa_sub])]),
        ]
        with self.assertRaises(ValueError):
            DataclassCMSub(micros=nested_bad, label="nested_bad")
        with self.assertRaises(ValueError):
            CombatManeuver(micros=[CustomInitNoSuperCM([atk]), PlainCMSub(micros=[pa])])

        nested_ok = DataclassCMSub(
            micros=[
                CustomInitSuperCM([pa_sub]),
                PlainCMSub(micros=[CustomInitNoSuperCM([atk])]),
            ],
            label="nested_ok",
        )
        self.assertIs(nested_ok._has_preserve_attack, True)

    def test_attack_behavior_subclasses_single_multi_and_mixin(self):
        class _TagMixin:
            marker = True

        unit = _make_unit(tag=1)
        target = _make_target(tag=10)
        pa = PreserveAttack(unit, target, self.guard, 4)

        attack_specs = [
            (ShootTargetInRange, (unit, [target]), {}),
            (StutterUnitBack, (unit, target), {}),
            (StutterUnitForward, (unit, target), {}),
            (AttackTarget, (unit, target), {}),
            (AMove, (unit, target), {}),
            (
                ShootAndMoveToTarget,
                (unit, [target]),
                {"target": target, "grid": np.zeros((2, 2))},
            ),
        ]

        for base_cls, args, kwargs in attack_specs:
            single_cls = type(f"Single{base_cls.__name__}", (base_cls,), {})
            multi_cls = type(f"Multi{base_cls.__name__}", (single_cls,), {})
            mixin_cls = type(f"Mixin{base_cls.__name__}", (_TagMixin, base_cls), {})
            for tier, sub_cls in [
                ("single", single_cls),
                ("multi", multi_cls),
                ("mixin", mixin_cls),
            ]:
                with self.subTest(base=base_cls.__name__, tier=tier):
                    atk_sub = sub_cls(*args, **kwargs)
                    with self.assertRaises(ValueError) as ctx:
                        CombatManeuver(micros=[atk_sub, pa])
                    self.assertIn(sub_cls.__name__, str(ctx.exception))

                    outer = CombatManeuver()
                    outer.add(CombatManeuver(micros=[atk_sub]))
                    with self.assertRaises(ValueError) as ctx2:
                        outer.add(pa)
                    self.assertIn(sub_cls.__name__, str(ctx2.exception))
                    self.assertEqual(len(outer.micros), 1)
                    self.assertIs(outer._has_preserve_attack, False)

    def test_deep_nesting_diamond_dag_and_cycles_no_recursion_error(self):
        depth = 1300
        u1 = _make_unit(tag=1)
        u2 = _make_unit(tag=2)
        target = _make_target(tag=10)
        atk1 = ShootTargetInRange(u1, [target])
        atk2 = StutterUnitBack(u2, target)
        pa1 = PreserveAttack(u1, target, self.guard, 4)

        # Deep valid nesting (>1200 levels)
        deep_pa = CombatManeuver(micros=[pa1])
        for _ in range(depth):
            deep_pa = CombatManeuver(micros=[deep_pa])
        self.assertIs(deep_pa._has_preserve_attack, True)
        deep_valid = CombatManeuver(micros=[deep_pa, atk1])
        self.assertIs(deep_valid._has_preserve_attack, True)

        # Deep invalid nesting: attack deep inside, PreserveAttack added after
        deep_atk = CombatManeuver(micros=[atk1])
        for _ in range(depth):
            deep_atk = CombatManeuver(micros=[deep_atk])
        with self.assertRaises(ValueError):
            CombatManeuver(micros=[deep_atk, pa1])
        with self.assertRaises(ValueError):
            deep_atk.add(pa1)
        self.assertEqual(len(deep_atk.micros), 1)
        self.assertIs(deep_atk._has_preserve_attack, False)

        # Deep invalid nesting: attack outside, PreserveAttack deep inside
        with self.assertRaises(ValueError):
            CombatManeuver(micros=[atk1, deep_pa])

        # Diamond DAG cases
        shared_atk = CombatManeuver(micros=[atk1])
        diamond_bad = CombatManeuver(micros=[shared_atk, shared_atk])
        with self.assertRaises(ValueError):
            diamond_bad.add(pa1)
        self.assertEqual(len(diamond_bad.micros), 2)
        self.assertIs(diamond_bad._has_preserve_attack, False)

        shared_pa = CombatManeuver(micros=[pa1])
        diamond_ok = CombatManeuver(micros=[shared_pa, shared_pa, atk1])
        self.assertIs(diamond_ok._has_preserve_attack, True)

        with self.assertRaises(ValueError):
            CombatManeuver(micros=[shared_atk, shared_pa, shared_atk])

        diamond_ok_diff = CombatManeuver(micros=[shared_pa, atk2, shared_pa])
        self.assertIs(diamond_ok_diff._has_preserve_attack, True)

        # Self-cycle and mutual cycle with subclass maneuvers
        class CycleCMSub(CombatManeuver):
            pass

        self_cm = CycleCMSub(micros=[atk1])
        self_cm.add(self_cm)
        with self.assertRaises(ValueError):
            self_cm.add(pa1)
        self.assertEqual(len(self_cm.micros), 2)
        self.assertIs(self_cm._has_preserve_attack, False)

        m_a = CycleCMSub(micros=[atk1])
        m_b = CombatManeuver(micros=[m_a])
        m_a.add(m_b)
        with self.assertRaises(ValueError):
            m_a.add(pa1)
        self.assertEqual(len(m_a.micros), 2)
        self.assertIs(m_a._has_preserve_attack, False)

    def test_exception_rollback_value_error_and_runtime_error(self):
        class _ExplodingUnit:
            def __init__(self, armed=True):
                self.armed = armed

            @property
            def tag(self):
                if self.armed:
                    raise RuntimeError("tag boom")
                return 3

        u1 = _make_unit(tag=1)
        u2 = _make_unit(tag=2)
        u_boom = _ExplodingUnit(armed=True)
        u_armed = _ExplodingUnit(armed=False)
        target = _make_target(tag=10)
        atk1 = ShootTargetInRange(u1, [target])
        atk2 = StutterUnitBack(u2, target)
        atk_boom = ShootTargetInRange(u_boom, [target])
        atk_armed = ShootTargetInRange(u_armed, [target])
        pa1 = PreserveAttack(u1, target, self.guard, 4)
        pa2 = PreserveAttack(u2, target, self.guard, 4)
        pa_boom = PreserveAttack(u_boom, target, self.guard, 4)

        # RuntimeError rollback on add() when _has_preserve_attack is False
        cm_false = CombatManeuver(micros=[atk_boom])
        with self.assertRaisesRegex(RuntimeError, "tag boom"):
            cm_false.add(pa1)
        self.assertEqual(cm_false.micros, [atk_boom])
        self.assertIs(cm_false._has_preserve_attack, False)
        self.assertNotIn("_has_preserve_attack", cm_false.__dict__)

        # RuntimeError rollback when adding exploding PreserveAttack to empty maneuver
        cm_empty = CombatManeuver()
        with self.assertRaisesRegex(RuntimeError, "tag boom"):
            cm_empty.add(pa_boom)
        self.assertEqual(cm_empty.micros, [])
        self.assertIs(cm_empty._has_preserve_attack, False)
        self.assertNotIn("_has_preserve_attack", cm_empty.__dict__)

        # RuntimeError rollback on add() preserves existing True
        cm_true = CombatManeuver(micros=[pa1, atk_armed])
        self.assertIs(cm_true._has_preserve_attack, True)
        u_armed.armed = True
        with self.assertRaisesRegex(RuntimeError, "tag boom"):
            cm_true.add(pa2)
        self.assertEqual(cm_true.micros, [pa1, atk_armed])
        self.assertIs(cm_true._has_preserve_attack, True)

        # ValueError rollback on add() preserves existing True and False
        cm_ve_false = CombatManeuver(micros=[atk1])
        with self.assertRaises(ValueError):
            cm_ve_false.add(pa1)
        self.assertEqual(cm_ve_false.micros, [atk1])
        self.assertIs(cm_ve_false._has_preserve_attack, False)
        self.assertNotIn("_has_preserve_attack", cm_ve_false.__dict__)

        cm_ve_true = CombatManeuver(micros=[pa1, atk2])
        with self.assertRaises(ValueError):
            cm_ve_true.add(pa2)
        self.assertEqual(cm_ve_true.micros, [pa1, atk2])
        self.assertIs(cm_ve_true._has_preserve_attack, True)

        # Failed __init__ does not mutate caller's list
        caller_rt = [atk_boom, pa1]
        with self.assertRaisesRegex(RuntimeError, "tag boom"):
            CombatManeuver(micros=caller_rt)
        self.assertEqual(caller_rt, [atk_boom, pa1])

        caller_ve = [atk1, pa1]
        with self.assertRaises(ValueError):
            CombatManeuver(micros=caller_ve)
        self.assertEqual(caller_ve, [atk1, pa1])

    def test_dataclass_invariants_and_list_identity(self):
        u1 = _make_unit(tag=1)
        target = _make_target(tag=10)
        atk1 = ShootTargetInRange(u1, [target])
        atk2 = StutterUnitBack(u1, target)
        pa1 = PreserveAttack(u1, target, self.guard, 4)

        self.assertEqual(
            [f.name for f in dataclasses.fields(CombatManeuver)], ["micros"]
        )
        self.assertEqual(repr(CombatManeuver()), "CombatManeuver(micros=[])")
        self.assertEqual(CombatManeuver([atk1]), CombatManeuver([atk1]))
        self.assertNotEqual(CombatManeuver([atk1]), CombatManeuver([atk2]))

        caller_list = [atk1]
        cm_alias = CombatManeuver(micros=caller_list)
        self.assertIs(cm_alias.micros, caller_list)
        self.assertNotIn("_has_preserve_attack", cm_alias.__dict__)

        cm_empty = CombatManeuver()
        self.assertNotIn("_has_preserve_attack", cm_empty.__dict__)
        cm_empty.add(atk1)
        cm_empty.add(CombatManeuver(micros=[atk2]))
        self.assertNotIn("_has_preserve_attack", cm_empty.__dict__)

        cm_empty_pa = CombatManeuver()
        cm_empty_pa.add(pa1)
        self.assertIn("_has_preserve_attack", cm_empty_pa.__dict__)
        self.assertIs(cm_empty_pa._has_preserve_attack, True)

    def test_mocks_and_truthy_non_bool_do_not_trigger_validation(self):
        plain_mock = Mock()
        magic_mock = MagicMock()
        truthy_int = SimpleNamespace(_has_preserve_attack=1)
        truthy_str = SimpleNamespace(_has_preserve_attack="yes")
        truthy_list = SimpleNamespace(_has_preserve_attack=[True])
        truthy_obj = SimpleNamespace(_has_preserve_attack=object())
        items = [
            plain_mock,
            magic_mock,
            truthy_int,
            truthy_str,
            truthy_list,
            truthy_obj,
        ]

        with patch.object(
            CombatManeuver,
            "_validate_order",
            side_effect=AssertionError("must not run"),
        ):
            cm_init = CombatManeuver(micros=items)
            self.assertIs(cm_init._has_preserve_attack, False)
            self.assertNotIn("_has_preserve_attack", cm_init.__dict__)

            cm_add = CombatManeuver()
            for item in items:
                cm_add.add(item)
            self.assertIs(cm_add._has_preserve_attack, False)
            self.assertNotIn("_has_preserve_attack", cm_add.__dict__)

        self.assertFalse(plain_mock.called)
        self.assertEqual(plain_mock.mock_calls, [])
        self.assertFalse(magic_mock.called)
        self.assertEqual(magic_mock.mock_calls, [])

    def test_execute_short_circuit_and_order_equivalence(self):
        def _recorder(name, result, log):
            def _exec(ai, config, mediator):
                log.append(name)
                return result

            return SimpleNamespace(execute=_exec)

        # Empty maneuver returns False
        self.assertFalse(CombatManeuver().execute(None, {}, None))

        # Stops at first True (attack)
        log1: list[str] = []
        cm1 = CombatManeuver(
            micros=[
                _recorder("evasion", False, log1),
                _recorder("pa", False, log1),
                _recorder("atk", True, log1),
                _recorder("extra", True, log1),
            ]
        )
        self.assertTrue(cm1.execute(None, {}, None))
        self.assertEqual(log1, ["evasion", "pa", "atk"])

        # Evasion short-circuits PreserveAttack and attack
        log2: list[str] = []
        cm2 = CombatManeuver(
            micros=[
                _recorder("evasion", True, log2),
                _recorder("pa", True, log2),
                _recorder("atk", True, log2),
            ]
        )
        self.assertTrue(cm2.execute(None, {}, None))
        self.assertEqual(log2, ["evasion"])

        # PreserveAttack short-circuits attack
        log3: list[str] = []
        cm3 = CombatManeuver(
            micros=[
                _recorder("evasion", False, log3),
                _recorder("pa", True, log3),
                _recorder("atk", True, log3),
            ]
        )
        self.assertTrue(cm3.execute(None, {}, None))
        self.assertEqual(log3, ["evasion", "pa"])

        # All False returns False after visiting all in order
        log4: list[str] = []
        cm4 = CombatManeuver(
            micros=[
                _recorder("a", False, log4),
                CombatManeuver(
                    micros=[_recorder("b", False, log4), _recorder("c", False, log4)]
                ),
                _recorder("d", False, log4),
            ]
        )
        self.assertFalse(cm4.execute(None, {}, None))
        self.assertEqual(log4, ["a", "b", "c", "d"])


class TestCombatManeuverR5RollbackRegressions(unittest.TestCase):
    def setUp(self):
        self.guard = AttackCompletionGuard()

    def _snapshot(self, cm: CombatManeuver):
        return (
            cm.micros,
            id(cm.micros),
            list(cm.micros),
            cm._has_preserve_attack,
            "_has_preserve_attack" in cm.__dict__,
        )

    def _assert_unchanged(self, cm: CombatManeuver, before) -> None:
        orig_list, orig_id, orig_items, orig_flag, orig_in_dict = before
        self.assertIs(cm.micros, orig_list)
        self.assertEqual(id(cm.micros), orig_id)
        self.assertEqual(len(cm.micros), len(orig_items))
        for actual, expected in zip(cm.micros, orig_items, strict=True):
            self.assertIs(actual, expected)
        self.assertIs(cm._has_preserve_attack, orig_flag)
        self.assertEqual("_has_preserve_attack" in cm.__dict__, orig_in_dict)

    def _make_states(self, atk1, pa1):
        empty = CombatManeuver()
        self.assertIs(empty._has_preserve_attack, False)
        self.assertNotIn("_has_preserve_attack", empty.__dict__)

        non_pa = CombatManeuver(micros=[atk1])
        self.assertIs(non_pa._has_preserve_attack, False)
        self.assertNotIn("_has_preserve_attack", non_pa.__dict__)

        pa_enabled = CombatManeuver(micros=[pa1, atk1])
        self.assertIs(pa_enabled._has_preserve_attack, True)
        self.assertIn("_has_preserve_attack", pa_enabled.__dict__)

        return [
            ("empty", empty),
            ("non_pa", non_pa),
            ("pa_enabled", pa_enabled),
        ]

    def _make_exploding_factories(self, unit, target):
        class _ExplodingPlainBehavior:
            @property
            def _has_preserve_attack(self) -> bool:
                raise RuntimeError("property boom")

            def execute(self, ai, config, mediator) -> bool:
                return False

        class _ExplodingCMSub(CombatManeuver):
            def __init__(self, micros=None) -> None:
                self.micros = [] if micros is None else micros

            @property
            def _has_preserve_attack(self) -> bool:
                raise RuntimeError("property boom")

        @dataclasses.dataclass
        class _ExplodingPASub(PreserveAttack):
            @property  # type: ignore[override]
            def _has_preserve_attack(self) -> bool:
                raise RuntimeError("property boom")

        return [
            ("plain_behavior", _ExplodingPlainBehavior),
            ("combat_maneuver_subclass", _ExplodingCMSub),
            (
                "preserve_attack_subclass",
                lambda: _ExplodingPASub(unit, target, self.guard, 4),
            ),
        ]

    def test_exploding_has_preserve_attack_property_add_rollback(self):
        u1 = _make_unit(tag=1)
        target = _make_target(tag=10)
        atk1 = ShootTargetInRange(u1, [target])
        pa1 = PreserveAttack(u1, target, self.guard, 4)

        for state_name, cm in self._make_states(atk1, pa1):
            for kind_name, factory in self._make_exploding_factories(u1, target):
                with self.subTest(state=state_name, kind=kind_name):
                    before = self._snapshot(cm)
                    with self.assertRaisesRegex(RuntimeError, "property boom"):
                        cm.add(factory())
                    self._assert_unchanged(cm, before)

    def test_validate_order_failures_and_nested_micros_add_rollback(self):
        class _ExplodingUnit:
            def __init__(self, armed=True):
                self.armed = armed

            @property
            def tag(self):
                if self.armed:
                    raise RuntimeError("tag boom")
                return 3

        class _ExplodingNestedMicrosCM(CombatManeuver):
            _has_preserve_attack = True

            def __init__(self) -> None:
                pass

            @property  # type: ignore[override]
            def micros(self):
                raise RuntimeError("micros boom")

            @micros.setter
            def micros(self, value) -> None:
                pass

        u1 = _make_unit(tag=1)
        u2 = _make_unit(tag=2)
        target = _make_target(tag=10)
        atk1 = ShootTargetInRange(u1, [target])
        atk2 = StutterUnitBack(u2, target)
        pa1 = PreserveAttack(u1, target, self.guard, 4)
        pa2 = PreserveAttack(u2, target, self.guard, 4)

        # ValueError wrong order (non-PA direct, PA-enabled direct, nested child PA)
        cm_ve_non_pa = CombatManeuver(micros=[atk1])
        before = self._snapshot(cm_ve_non_pa)
        with self.assertRaises(ValueError):
            cm_ve_non_pa.add(pa1)
        self._assert_unchanged(cm_ve_non_pa, before)

        cm_ve_pa = CombatManeuver(micros=[pa1, atk2])
        before = self._snapshot(cm_ve_pa)
        with self.assertRaises(ValueError):
            cm_ve_pa.add(pa2)
        self._assert_unchanged(cm_ve_pa, before)

        cm_ve_nested = CombatManeuver(micros=[atk1])
        before = self._snapshot(cm_ve_nested)
        with self.assertRaises(ValueError):
            cm_ve_nested.add(CombatManeuver(micros=[pa1]))
        self._assert_unchanged(cm_ve_nested, before)

        # RuntimeError from exploding unit.tag on PA and attack
        cm_empty_tag = CombatManeuver()
        before = self._snapshot(cm_empty_tag)
        with self.assertRaisesRegex(RuntimeError, "tag boom"):
            cm_empty_tag.add(
                PreserveAttack(_ExplodingUnit(True), target, self.guard, 4)
            )
        self._assert_unchanged(cm_empty_tag, before)

        atk_boom = ShootTargetInRange(_ExplodingUnit(True), [target])
        cm_non_pa_tag = CombatManeuver(micros=[atk_boom])
        before = self._snapshot(cm_non_pa_tag)
        with self.assertRaisesRegex(RuntimeError, "tag boom"):
            cm_non_pa_tag.add(pa1)
        self._assert_unchanged(cm_non_pa_tag, before)

        u_armed = _ExplodingUnit(False)
        cm_pa_tag = CombatManeuver(micros=[pa1, ShootTargetInRange(u_armed, [target])])
        u_armed.armed = True
        before = self._snapshot(cm_pa_tag)
        with self.assertRaisesRegex(RuntimeError, "tag boom"):
            cm_pa_tag.add(pa2)
        self._assert_unchanged(cm_pa_tag, before)

        # RuntimeError from exploding nested .micros property
        for state_name, cm in self._make_states(atk1, pa1):
            with self.subTest(nested_micros_state=state_name):
                before = self._snapshot(cm)
                with self.assertRaisesRegex(RuntimeError, "micros boom"):
                    cm.add(_ExplodingNestedMicrosCM())
                self._assert_unchanged(cm, before)

    def test_validate_order_base_exception_add_rollback(self):
        class _CustomBaseBoom(BaseException):
            pass

        class _ExplodingBaseUnit:
            @property
            def tag(self):
                raise _CustomBaseBoom("tag base boom")

        class _ExplodingBaseNestedMicrosCM(CombatManeuver):
            _has_preserve_attack = True

            def __init__(self) -> None:
                pass

            @property  # type: ignore[override]
            def micros(self):
                raise _CustomBaseBoom("micros base boom")

            @micros.setter
            def micros(self, value) -> None:
                pass

        u1 = _make_unit(tag=1)
        target = _make_target(tag=10)
        atk1 = ShootTargetInRange(u1, [target])
        pa1 = PreserveAttack(u1, target, self.guard, 4)

        cm_empty = CombatManeuver()
        before = self._snapshot(cm_empty)
        with self.assertRaisesRegex(_CustomBaseBoom, "tag base boom"):
            cm_empty.add(PreserveAttack(_ExplodingBaseUnit(), target, self.guard, 4))
        self._assert_unchanged(cm_empty, before)

        cm_non_pa = CombatManeuver(micros=[atk1])
        before = self._snapshot(cm_non_pa)
        with self.assertRaisesRegex(_CustomBaseBoom, "micros base boom"):
            cm_non_pa.add(_ExplodingBaseNestedMicrosCM())
        self._assert_unchanged(cm_non_pa, before)

        cm_pa = CombatManeuver(micros=[pa1, atk1])
        before = self._snapshot(cm_pa)
        with self.assertRaisesRegex(_CustomBaseBoom, "micros base boom"):
            cm_pa.add(_ExplodingBaseNestedMicrosCM())
        self._assert_unchanged(cm_pa, before)

    def test_init_and_dataclass_post_init_exploding_property_caller_list_untouched(
        self,
    ):
        @dataclasses.dataclass
        class _DataclassCMSub(CombatManeuver):
            label: str = "dc"

        u1 = _make_unit(tag=1)
        target = _make_target(tag=10)
        atk1 = ShootTargetInRange(u1, [target])

        for kind_name, factory in self._make_exploding_factories(u1, target):
            with self.subTest(kind=kind_name):
                bad = factory()
                caller = [atk1, bad]
                orig_id = id(caller)
                orig_items = list(caller)
                with self.assertRaisesRegex(RuntimeError, "property boom"):
                    CombatManeuver(micros=caller)
                self.assertEqual(id(caller), orig_id)
                self.assertEqual(len(caller), len(orig_items))
                for actual, expected in zip(caller, orig_items, strict=True):
                    self.assertIs(actual, expected)

                caller_dc = [atk1, bad]
                orig_dc_id = id(caller_dc)
                orig_dc_items = list(caller_dc)
                with self.assertRaisesRegex(RuntimeError, "property boom"):
                    _DataclassCMSub(micros=caller_dc, label="boom")
                self.assertEqual(id(caller_dc), orig_dc_id)
                self.assertEqual(len(caller_dc), len(orig_dc_items))
                for actual, expected in zip(caller_dc, orig_dc_items, strict=True):
                    self.assertIs(actual, expected)

    def test_attribute_error_property_fallback_skips_validation(self):
        class _AttrErrorBehavior:
            @property
            def _has_preserve_attack(self) -> bool:
                raise AttributeError("missing dynamic attr")

            def execute(self, ai, config, mediator) -> bool:
                return False

        u1 = _make_unit(tag=1)
        target = _make_target(tag=10)
        atk1 = ShootTargetInRange(u1, [target])
        pa1 = PreserveAttack(u1, target, self.guard, 4)

        for state_name, cm in self._make_states(atk1, pa1):
            with self.subTest(state=state_name):
                orig_list, orig_id, orig_items, orig_flag, orig_in_dict = (
                    self._snapshot(cm)
                )
                behavior = _AttrErrorBehavior()
                with patch.object(
                    CombatManeuver,
                    "_validate_order",
                    side_effect=AssertionError("must not run"),
                ):
                    cm.add(behavior)
                self.assertIs(cm.micros, orig_list)
                self.assertEqual(id(cm.micros), orig_id)
                self.assertEqual(len(cm.micros), len(orig_items) + 1)
                self.assertIs(cm.micros[-1], behavior)
                self.assertIs(cm._has_preserve_attack, orig_flag)
                self.assertEqual("_has_preserve_attack" in cm.__dict__, orig_in_dict)

    def test_custom_true_property_valid_and_invalid_order(self):
        class _TruePropertyBehavior(CombatManeuver):
            def __init__(self, micros) -> None:
                self.micros = micros

            @property
            def _has_preserve_attack(self) -> bool:
                return True

        u1 = _make_unit(tag=1)
        u2 = _make_unit(tag=2)
        target = _make_target(tag=10)
        atk1 = ShootTargetInRange(u1, [target])
        atk2 = StutterUnitBack(u2, target)
        pa1 = PreserveAttack(u1, target, self.guard, 4)
        pa2 = PreserveAttack(u2, target, self.guard, 4)

        cm_ok = CombatManeuver()
        tp_ok = _TruePropertyBehavior([pa1, atk1])
        cm_ok.add(tp_ok)
        self.assertEqual(len(cm_ok.micros), 1)
        self.assertIs(cm_ok.micros[0], tp_ok)
        self.assertIs(cm_ok._has_preserve_attack, True)
        self.assertIn("_has_preserve_attack", cm_ok.__dict__)

        cm_bad_non_pa = CombatManeuver(micros=[atk1])
        before = self._snapshot(cm_bad_non_pa)
        with self.assertRaises(ValueError):
            cm_bad_non_pa.add(_TruePropertyBehavior([pa1]))
        self._assert_unchanged(cm_bad_non_pa, before)

        cm_bad_pa = CombatManeuver(micros=[pa1, atk2])
        before = self._snapshot(cm_bad_pa)
        with self.assertRaises(ValueError):
            cm_bad_pa.add(_TruePropertyBehavior([pa2]))
        self._assert_unchanged(cm_bad_pa, before)


if __name__ == "__main__":
    unittest.main()
