import json
import unittest
from copy import deepcopy
from unittest.mock import patch
from urllib.error import HTTPError

from scripts import update_f1_content as updater


class RefreshTests(unittest.TestCase):
    def setUp(self):
        self.data = json.loads(updater.CONTENT_FILE.read_bytes())
        updater.finalize(self.data)
        self.old = deepcopy(self.data)
        self.year = self.data["meta"]["season"] + 1
        self.race = dict(season=str(self.year), round="1", raceName="Opener")
        self.rows = [
            dict(position=str(i), points=str(26 - i), Driver=dict(familyName=f"D{i}"),
                 Constructor=dict(name=f"T{i}"), Constructors=[dict(name=f"T{i}")])
            for i in range(1, 12)
        ]
        self.table = dict(self.race, DriverStandings=self.rows, ConstructorStandings=self.rows)
        self.race["Results"] = self.rows[:3]
        self.events = [self.race, dict(season=self.year, round="2", raceName="Second",
                                       date="March", Circuit=dict(Location=dict(country="UK")))]
        self.api = self.enterContext(patch.object(updater, "fetch_json", side_effect=self.fetch))
        self.feed = self.enterContext(patch.object(updater, "fetch_rss_feed", return_value=[]))

    def fetch(self, url):
        if "last/results" in url:
            return {"MRData": {"RaceTable": {"Races": [self.race]}}}
        if "Standings" in url:
            return {"MRData": {"StandingsTable": {"StandingsLists": [deepcopy(self.table)]}}}
        return {"MRData": {"total": len(self.events), "RaceTable": {"Races": self.events}}}

    def test_offseason_404_with_partial_rss_success(self):
        self.api.side_effect = HTTPError("url", 404, "missing", {}, None)
        self.feed.side_effect = [TimeoutError(), [{"headline": "Fresh"}], []]
        updater.refresh(self.data, self.year)
        self.assertIn("Fresh", [item["headline"] for item in self.data["news"]])
        self.assertEqual(self.data["news"][0]["headline"], self.old["news"][0]["headline"])
        self.old["news"] = self.data["news"]
        self.assertEqual(self.data, self.old)

    def test_incomplete_or_stale_data(self):
        for obj, key, value in [
            (self.race, "Results", []), (self.race, "season", self.year - 1),
            (self.table, "round", "2"), (self.table, "ConstructorStandings", []),
            (self.rows[0], "points", "0"), (self.rows[0], "points", "bad"),
        ]:
            with self.subTest(key=key), patch.dict(obj, {key: value}):
                updater.refresh(self.data, self.year)
                self.assertEqual(self.data, self.old)

    def test_opener_despite_rss_failure_then_api_outage(self):
        self.feed.side_effect = TimeoutError()
        updater.refresh(self.data, self.year)
        self.assertEqual(self.data["news"], self.old["news"])
        self.assertEqual(self.data["meta"]["season"], self.year)
        self.assertFalse(self.data["meta"]["final"])
        self.assertEqual(self.data["drivers"][0]["points"], 25)
        self.assertEqual(self.data["constructors"][0]["name"], "T1")
        self.assertEqual(self.data["podium"]["rows"][0]["name"], "D1")
        self.assertEqual(self.data["nextRace"]["name"], "Second")
        saved = deepcopy(self.data)
        self.api.side_effect = TimeoutError()
        updater.refresh(self.data, self.year)
        self.assertEqual(self.data, saved)

    def test_final_round_and_rollover(self):
        self.events.pop()
        updater.refresh(self.data, self.year)
        self.assertTrue(self.data["meta"]["final"])
        self.assertIn(str(self.year), self.data["stats"][1]["label"])
        saved = deepcopy(self.data)
        updater.refresh(self.data, self.year + 1)
        self.assertEqual(self.data, saved)

    def test_no_timestamp_only_write(self):
        self.api.side_effect = TimeoutError()
        with patch.object(updater, "CONTENT_FILE") as path:
            path.read_text.return_value = json.dumps(self.data)
            updater.main()
            path.write_text.assert_not_called()
