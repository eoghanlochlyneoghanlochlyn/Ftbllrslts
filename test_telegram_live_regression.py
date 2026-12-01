"""Live Telegram regression tests for goal edits and final-score consistency.

This test deliberately sends clearly-labelled test messages to the configured
Telegram channel. The first message is sent as TBD, left visible briefly, and
then edited through the same production functions used by the live bot.
"""

import os
import time
import unittest
import uuid

import main
from event_detector import detect_state_changes, get_goal_info
from formatter import format_score
from state_manager import get_match_state, find_goal


RUN_TAG = uuid.uuid4().hex[:8].upper()


def _message_id(response):
    if not isinstance(response, dict) or response.get("ok") is not True:
        raise AssertionError(f"Telegram did not confirm the send/edit: {response}")

    result = response.get("result")
    if not isinstance(result, dict) or result.get("message_id") is None:
        raise AssertionError(f"Telegram response has no message_id: {response}")

    return int(result["message_id"])


def _paragraph_texts(rich_message):
    return [
        block.get("text", "")
        for block in rich_message.get("blocks", [])
        if isinstance(block, dict) and block.get("type") == "paragraph"
    ]


class LiveTelegramRegressionTests(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        if not os.getenv("TELEGRAMBOT"):
            raise RuntimeError("GitHub secret TELEGRAMBOT is missing.")
        if not os.getenv("TELEGRAMCHANNEL"):
            raise RuntimeError("GitHub secret TELEGRAMCHANNEL is missing.")

    def test_01_tbd_goal_is_edited_in_the_same_telegram_message(self):
        """Send a real TBD goal, then enrich it through the production event loop."""

        snapshot = {
            "home": f"BNJ TEST HOME {RUN_TAG}",
            "away": f"BNJ TEST AWAY {RUN_TAG}",
            "league_fa": "آزمون زنده ربات",
            "start_formatted": "آزمون",
        }

        original_event = {
            "type": "Goal",
            "reactKey": f"live-tbd-original-{RUN_TAG}",
            "isHome": True,
            "time": 63,
            "player": {
                "id": None,
                "name": "TBD",
            },
        }

        match_state = {
            "event_keys": [],
            "goals": [],
        }

        sent_texts = []
        edit_responses = []
        edit_message_ids = []

        real_send = main.send_telegram
        real_edit = main.edit_telegram_message

        def tracked_send(text):
            sent_texts.append(text)
            return real_send(text)

        def tracked_edit(message_id, text):
            edit_message_ids.append(int(message_id))
            response = real_edit(message_id, text)
            edit_responses.append(response)
            return response

        main.send_telegram = tracked_send
        main.edit_telegram_message = tracked_edit

        try:
            goal_info = get_goal_info(original_event)
            self.assertIsNotNone(goal_info, "The synthetic TBD event was not recognized as a goal.")

            sent = main.process_new_goal(
                snapshot,
                match_state,
                goal_info,
            )
            self.assertTrue(sent, "The initial TBD goal post was not sent.")

            stored_goal = find_goal(
                match_state,
                goal_info["event_key"],
            )
            self.assertIsNotNone(stored_goal, "The sent goal was not saved in state.")

            original_message_id = stored_goal.get("telegram_message_id")
            self.assertIsNotNone(original_message_id, "The initial Telegram message_id was not saved.")
            original_message_id = int(original_message_id)

            self.assertEqual(len(sent_texts), 1, "The test should send exactly one initial goal post.")
            self.assertIn("TBD", sent_texts[0], "The initial Telegram post did not visibly contain TBD.")

            print(
                f"\n[TELEGRAM TEST] Initial TBD post sent. "
                f"message_id={original_message_id}. "
                "Keeping it visible for 15 seconds before editing..."
            )
            time.sleep(15)

            enriched_event = {
                "type": "Goal",
                "reactKey": f"live-tbd-enriched-{RUN_TAG}",
                "isHome": True,
                "time": 63,
                "player": {
                    "id": 987654321,
                    "name": f"TEST SCORER {RUN_TAG}",
                },
                "newScore": {
                    "home": 1,
                    "away": 0,
                },
            }

            changes = detect_state_changes(
                match_state,
                [enriched_event],
                snapshot,
            )

            self.assertEqual(
                changes.get("goals"),
                [],
                "The rebuilt event was incorrectly classified as a new goal; this would create a duplicate post.",
            )
            self.assertEqual(
                len(changes.get("updated_goals", [])),
                1,
                "The rebuilt event was not matched to the pending TBD goal.",
            )
            self.assertEqual(
                changes.get("events"),
                [],
                "The enriched goal was not removed from the new-event stream.",
            )

            main.process_live_events(
                snapshot,
                match_state,
                changes,
            )

            updated_goal = find_goal(
                match_state,
                goal_info["event_key"],
            )
            self.assertIsNotNone(updated_goal, "The original goal identity disappeared from state.")
            self.assertEqual(
                len(match_state.get("goals", [])),
                1,
                "A duplicate goal entry was created in state.",
            )
            self.assertEqual(
                int(updated_goal.get("telegram_message_id")),
                original_message_id,
                "The goal message_id changed instead of editing the original post.",
            )
            self.assertFalse(
                updated_goal.get("needs_update", True),
                "The goal remains marked as awaiting enrichment.",
            )
            self.assertEqual(
                updated_goal.get("player_name"),
                f"TEST SCORER {RUN_TAG}",
                "The enriched scorer was not saved to state.",
            )

            self.assertEqual(
                edit_message_ids,
                [original_message_id],
                "The edit call did not target exactly the original Telegram message.",
            )
            self.assertEqual(
                len(edit_responses),
                1,
                "The production event loop did not perform exactly one Telegram edit.",
            )
            edited_message_id = _message_id(edit_responses[0])
            self.assertEqual(
                edited_message_id,
                original_message_id,
                "Telegram returned a different message_id after editing.",
            )

            self.assertEqual(
                len(sent_texts),
                1,
                "A second Telegram post was sent instead of editing the first one.",
            )

            print(
                f"[TELEGRAM TEST] PASS: message_id={original_message_id} "
                "was edited in place; no second goal post was sent."
            )

        finally:
            main.send_telegram = real_send
            main.edit_telegram_message = real_edit

    def test_02_final_lineup_and_stats_posts_use_the_same_fotmob_score(self):
        """Exercise process_match with a deliberately conflicting stored score."""

        match_id = f"telegram-score-regression-{RUN_TAG.lower()}"

        snapshot = {
            "home": f"BNJ SCORE HOME {RUN_TAG}",
            "away": f"BNJ SCORE AWAY {RUN_TAG}",
            "league_fa": "آزمون یکسانی نتیجه",
            "lineup_type": None,
            "home_starters": [],
            "away_starters": [],
            "home_team": {
                "starters": [],
                "substitutes": [],
            },
            "away_team": {
                "starters": [],
                "substitutes": [],
            },
            "score": {
                "home": 2,
                "away": 1,
            },
            "stats": {
                "possession": {
                    "home": 57,
                    "away": 43,
                }
            },
        }

        state = {"matches": {}}
        match_state = get_match_state(
            state,
            match_id,
        )

        # Deliberately make the saved goal tally disagree with FotMob:
        # state says 1-0, while the verified snapshot score is 2-1.
        stale_event = {
            "type": "Goal",
            "reactKey": f"stale-score-goal-{RUN_TAG}",
            "isHome": True,
            "time": 12,
            "player": {
                "id": 111,
                "name": "Stale State Scorer",
            },
        }
        match_state["goals"] = [
            {
                "event_key": f"react:stale-score-goal-{RUN_TAG}",
                "player_id": 111,
                "player_name": "Stale State Scorer",
                "is_home": True,
                "minute": "12",
                "cancelled": False,
                "event": stale_event,
            }
        ]

        sent_rich_messages = []

        real_get_snapshot = main.get_match_snapshot
        real_get_events = main.get_match_events
        real_final_ready = main.is_final_result_ready
        real_send_rich = main.send_rich_message

        def tracked_rich_send(rich_message):
            response = real_send_rich(rich_message)
            sent_rich_messages.append((rich_message, response))
            return response

        main.get_match_snapshot = lambda _url: snapshot
        main.get_match_events = lambda _url: []
        main.is_final_result_ready = lambda _snapshot: True
        main.send_rich_message = tracked_rich_send

        try:
            self.assertEqual(
                {
                    "home": sum(
                        1 for goal in match_state["goals"]
                        if not goal.get("cancelled") and goal.get("is_home") is True
                    ),
                    "away": sum(
                        1 for goal in match_state["goals"]
                        if not goal.get("cancelled") and goal.get("is_home") is False
                    ),
                },
                {
                    "home": 1,
                    "away": 0,
                },
                "The synthetic stale score was not set up as intended.",
            )

            main.process_match(
                state,
                {
                    "id": match_id,
                    "url": "https://www.fotmob.com/match/telegram-regression-test",
                },
            )

            self.assertEqual(
                len(sent_rich_messages),
                2,
                "The production match flow did not send both final rich posts.",
            )

            lineup_message, lineup_response = sent_rich_messages[0]
            stats_message, stats_response = sent_rich_messages[1]

            lineup_message_id = _message_id(lineup_response)
            stats_message_id = _message_id(stats_response)

            expected_score = format_score(
                snapshot["score"],
                snapshot["home"],
                snapshot["away"],
            )

            lineup_paragraphs = _paragraph_texts(lineup_message)
            stats_paragraphs = _paragraph_texts(stats_message)

            self.assertIn(
                expected_score,
                lineup_paragraphs,
                f"The lineup/rating post did not show FotMob's score {expected_score!r}.",
            )
            self.assertIn(
                expected_score,
                stats_paragraphs,
                f"The team-stats post did not show the same FotMob score {expected_score!r}.",
            )

            lineup_score_lines = [
                line for line in lineup_paragraphs
                if snapshot["home"] in line and snapshot["away"] in line
            ]
            stats_score_lines = [
                line for line in stats_paragraphs
                if snapshot["home"] in line and snapshot["away"] in line
            ]

            self.assertEqual(
                lineup_score_lines,
                stats_score_lines,
                "The two final posts contain different score lines.",
            )

            self.assertTrue(
                match_state.get("finished_sent"),
                "The production flow did not mark both final messages as sent.",
            )

            print(
                f"[TELEGRAM TEST] PASS: final lineup post "
                f"message_id={lineup_message_id}; "
                f"final stats post message_id={stats_message_id}; "
                f"both display {expected_score!r}."
            )

        finally:
            main.get_match_snapshot = real_get_snapshot
            main.get_match_events = real_get_events
            main.is_final_result_ready = real_final_ready
            main.send_rich_message = real_send_rich


if __name__ == "__main__":
    unittest.main(verbosity=2)
