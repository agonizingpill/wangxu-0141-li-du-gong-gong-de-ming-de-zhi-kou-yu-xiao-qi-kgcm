"""榕堤路换门牌验收:一户一块、整箱签领、按街查询、回执重试。"""
import threading
import time
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from domain import readbacks, roads
from domain.seed import seed
from runtime import dispatch
from runtime.errors import BusinessError
from runtime.storage import transaction
from tests.support import BusinessCase


class HouseholdClaimTests(BusinessCase):
    kind = 'readbacks'

    def test_second_plate_for_same_household_is_rejected(self):
        with self.assertRaises(BusinessError) as failure:
            readbacks.apply(self.conn, {**self.payload, "ref": "slip-32-bis"}, "operator")
        self.assertEqual(failure.exception.code, "already_claimed")
        self.assertIsNone(readbacks.current(self.conn, "slip-32-bis"))

    def test_duplicate_registration_cannot_supply_a_second_plate(self):
        roads.apply(self.conn, {"ref": "road-carp-dup", "official": "鲤鱼巷", "first_no": 2,
                                "last_no": 62, "parity": "even", "districts": "d-north"}, "operator")
        with self.assertRaises(BusinessError) as failure:
            readbacks.apply(self.conn, {**self.payload, "ref": "slip-32-dup", "roads": "road-carp-dup"}, "operator")
        self.assertEqual(failure.exception.code, "already_claimed")

    def test_neighbour_household_still_claimable(self):
        row = readbacks.apply(self.conn, {**self.payload, "ref": "slip-34", "house_no": 34}, "operator")
        self.assertEqual(row["revision"], 1)

    def test_withdrawal_returns_the_household_plate(self):
        readbacks.withdraw(self.conn, {"ref": "slip-32", "expected_revision": 1, "reason": "plate returned"}, "admin")
        row = readbacks.apply(self.conn, {**self.payload, "ref": "slip-32-new"}, "operator")
        self.assertEqual(row["revision"], 1)

    def test_update_cannot_take_another_slips_household(self):
        readbacks.apply(self.conn, {**self.payload, "ref": "slip-34", "house_no": 34}, "operator")
        with self.assertRaises(BusinessError) as failure:
            readbacks.apply(self.conn, {**self.payload, "expected_revision": 1, "house_no": 34}, "operator")
        self.assertEqual(failure.exception.code, "already_claimed")
        kept = readbacks.current(self.conn, "slip-32")
        self.assertEqual((kept["revision"], kept["house_no"]), (1, 32))

    def test_update_moves_the_claim_to_the_new_household(self):
        readbacks.apply(self.conn, {**self.payload, "expected_revision": 1, "house_no": 36}, "operator")
        freed = readbacks.apply(self.conn, {**self.payload, "ref": "slip-32-again"}, "operator")
        self.assertEqual(freed["house_no"], 32)
        with self.assertRaises(BusinessError) as failure:
            readbacks.apply(self.conn, {**self.payload, "ref": "slip-36", "house_no": 36}, "operator")
        self.assertEqual(failure.exception.code, "already_claimed")


class RongdiStoryTests(unittest.TestCase):
    """The 榕堤路 scenario end to end through the command dispatcher."""

    def setUp(self):
        self.directory = self.enterContext(TemporaryDirectory())
        self.path = str(Path(self.directory) / "rongdi.sqlite3")
        with transaction(self.path) as conn:
            seed(conn)
        self.call("road-range", {"ref": "rt-east", "official": "榕堤路", "first_no": 1,
                                 "last_no": 100, "parity": "both", "districts": "d-north"})

    def call(self, command, body, role="operator", key=None):
        return dispatch.invoke(command, body, role, self.path, key)

    def street_slips(self):
        entries, after = [], ""
        while True:
            body = {"official": "榕堤路", "limit": 1000}
            if after:
                body["after"] = after
            page = self.call("list-address-slip", body, "viewer")
            entries += page["entries"]
            if not page["after"]:
                return entries
            after = page["after"]

    def register_west(self, count):
        for i in range(count):
            self.call("road-range", {"ref": f"rt-west-{i:03d}", "official": "榕堤路", "first_no": 2,
                                     "last_no": 100, "parity": "even", "districts": "d-north"})

    def submit_box(self, roads_ref, batch_ref, team):
        self.call("address-slip-batch", {"ref": batch_ref, "roads": roads_ref, "editions": "release-north",
                                         "incoming": "榕堤路换门牌", "purpose": "换牌", "source": team})

    def test_simultaneous_claims_one_plate_each_and_the_even_box_to_one_team(self):
        self.register_west(1)
        threads = [threading.Thread(target=self.submit_box, args=("rt-east", "box-east", "东队")),
                   threading.Thread(target=self.submit_box, args=("rt-west-000", "box-west", "西队"))]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        by_house = {}
        for slip in self.street_slips():
            by_house.setdefault(slip["house_no"], []).append(slip)
        self.assertEqual(sorted(by_house), list(range(1, 101)))
        self.assertTrue(all(len(slips) == 1 for slips in by_house.values()))
        even_owners = {by_house[number][0]["source"] for number in range(2, 101, 2)}
        self.assertEqual(len(even_owners), 1)

    def test_late_record_leaves_claimed_house_and_offers_the_new_number(self):
        self.submit_box("rt-east", "box-east", "东队")
        self.call("road-range", {"ref": "rt-west-late", "official": "榕堤路", "first_no": 100,
                                 "last_no": 102, "parity": "even", "districts": "d-north"})
        with self.assertRaises(BusinessError) as failure:
            self.call("address-slip", {"ref": "late-100", "house_no": 100, "incoming": "榕堤路100号",
                                       "purpose": "换牌", "editions": "release-north",
                                       "roads": "rt-west-late", "source": "西队"})
        self.assertEqual(failure.exception.code, "already_claimed")
        owners = [s["source"] for s in self.street_slips() if s["house_no"] == 100]
        self.assertEqual(owners, ["东队"])
        new = self.call("address-slip", {"ref": "late-102", "house_no": 102, "incoming": "榕堤路102号",
                                         "purpose": "换牌", "editions": "release-north",
                                         "roads": "rt-west-late", "source": "西队"})
        self.assertEqual(new["delivery_form"], "北埠 榕堤路102号")

    def test_interrupted_receipt_retry_returns_the_same_plate(self):
        self.call("road-range", {"ref": "rt-west-late", "official": "榕堤路", "first_no": 100,
                                 "last_no": 102, "parity": "even", "districts": "d-north"})
        body = {"ref": "late-102", "house_no": 102, "incoming": "榕堤路102号", "purpose": "换牌",
                "editions": "release-north", "roads": "rt-west-late", "source": "西队"}
        first = self.call("address-slip", body, key="receipt-102")
        retry = self.call("address-slip", body, key="receipt-102")
        self.assertEqual(first, retry)
        with self.assertRaises(BusinessError):
            self.call("address-slip", {**body, "incoming": "榕堤路102号后门"}, key="receipt-102")
        self.assertEqual(len([s for s in self.street_slips() if s["house_no"] == 102]), 1)

    def test_street_query_stays_within_four_milliseconds_at_240_registrations(self):
        import gc
        self.register_west(239)
        self.submit_box("rt-east", "box-east", "东队")
        for _ in range(3):  # 库管员连查之前,查询路径先热起来
            self.street_slips()
        gc.collect()
        gc.disable()
        try:
            samples = []
            for _ in range(40):
                start = time.perf_counter()
                slips = self.street_slips()
                samples.append((time.perf_counter() - start) * 1000)
        finally:
            gc.enable()
        self.assertEqual(len(slips), 100)
        self.assertGreaterEqual(sum(1 for ms in samples if ms <= 4.0), 38,
                                f"slowest samples: {sorted(samples)[-4:]}")

    def test_by_street_query_only_returns_that_street(self):
        self.submit_box("rt-east", "box-east", "东队")
        slips = self.street_slips()
        self.assertEqual(len(slips), 100)
        self.assertTrue(all(s["roads_ref"] == "rt-east" for s in slips))
        everything, after = [], ""
        while True:
            body = {"limit": 100}
            if after:
                body["after"] = after
            page = self.call("list-address-slip", body, "viewer")
            everything += page["entries"]
            if not page["after"]:
                break
            after = page["after"]
        self.assertIn("slip-32", {s["ref"] for s in everything})


if __name__ == "__main__":
    unittest.main()
