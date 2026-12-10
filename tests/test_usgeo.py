import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import usgeo  # noqa: E402
from usgeo import Geocoder, Places, build_places, parse_address, parse_census, zone_for  # noqa: E402

GAZ = ("USPS\tGEOID\tGEOIDFQ\tANSICODE\tNAME\tLSAD\tFUNCSTAT\tALAND\tAWATER\tALAND_SQMI\tAWATER_SQMI\tINTPTLAT\tINTPTLONG   \n"
       "NC\t3731060\tx\t1\tHickory city\t25\tA\t1\t1\t1\t1\t35.741068\t-81.322585\n"
       "CA\t0636770\tx\t1\tIrvine city\t25\tA\t1\t1\t1\t1\t33.678399\t-117.773285\n"
       "MO\t2965000\tx\t1\tSt. Louis city\t25\tA\t1\t1\t1\t1\t38.635699\t-90.244582\n"
       "AK\t0203000\tx\t1\tAnchorage municipality\t25\tA\t1\t1\t1\t1\t61.17\t-149.28\n"
       "TN\t4752006\tx\t1\tNashville-Davidson metropolitan government (balance)\t25\tA\t1\t1\t1\t1\t36.17\t-86.78\n")


class AddressTests(unittest.TestCase):
    def test_full_address(self):
        p = parse_address("Valley Hills Mall, 1960 US-70 SE, Hickory, NC 28602, USA")
        self.assertEqual(p, {"venue": "Valley Hills Mall", "street": "1960 US-70 SE", "city": "Hickory",
                             "state": "NC", "zip": "28602"})

    def test_motorsportreg_style(self):
        p = parse_address("Virginia International Raceway, Alton, VA US")
        self.assertEqual((p["venue"], p["city"], p["state"], p["street"]),
                         ("Virginia International Raceway", "Alton", "VA", None))

    def test_city_state_inline_and_full_name(self):
        self.assertEqual(parse_address("123 Main St, Austin TX 78701")["city"], "Austin")
        self.assertEqual(parse_address("Lodi, California")["state"], "CA")
        self.assertEqual(parse_address("Lodi, California")["city"], "Lodi")

    def test_cruiseinfinder_repeats(self):
        # Real LOCATION lines from CruiseInFinder's Maryland feed.
        p = parse_address("2485 Davidsonville Rd, Gambrills, MD, MD")
        self.assertEqual((p["street"], p["city"], p["state"]), ("2485 Davidsonville Rd", "Gambrills", "MD"))
        p = parse_address("F. Scott FItzgerald Theater, Rockville, MD, MD")
        self.assertEqual((p["venue"], p["city"], p["state"]), ("F. Scott FItzgerald Theater", "Rockville", "MD"))
        p = parse_address("603 Edmonston Drive, Rockville, MD 20851, Maryland, Rockville, MD, MD")
        self.assertEqual((p["street"], p["city"], p["state"], p["zip"], p["venue"]),
                         ("603 Edmonston Drive", "Rockville", "MD", "20851", None))
        p = parse_address("Safeway Shopping Center, 9803 Main St, Damascus, Maryland, 20872, USA, Damascus, MD, MD")
        self.assertEqual((p["venue"], p["street"], p["city"], p["state"], p["zip"]),
                         ("Safeway Shopping Center", "9803 Main St", "Damascus", "MD", "20872"))
        p = parse_address("16440 S Tamiami Trail, Fort Myers, FL, FL")
        self.assertEqual((p["street"], p["city"], p["state"], p["zip"]), ("16440 S Tamiami Trail", "Fort Myers", "FL", None))

    def test_no_state(self):
        p = parse_address("Hickory Motor Speedway")
        self.assertIsNone(p["state"])
        self.assertEqual(p["venue"], "Hickory Motor Speedway")


class ZoneTests(unittest.TestCase):
    def test_zones(self):
        self.assertEqual(str(zone_for("NC", 35.7, -81.3)), "America/New_York")
        self.assertEqual(str(zone_for("CA", 33.6, -117.7)), "America/Los_Angeles")
        self.assertEqual(str(zone_for("AZ", 33.4, -112.0)), "America/Phoenix")
        self.assertEqual(str(zone_for("TN", 36.16, -86.78)), "America/Chicago")      # Nashville
        self.assertEqual(str(zone_for("TN", 35.96, -83.92)), "America/New_York")     # Knoxville
        self.assertEqual(str(zone_for("TX", 31.76, -106.48)), "America/Denver")      # El Paso
        self.assertEqual(str(zone_for("FL", 30.16, -85.66)), "America/Chicago")      # Panama City
        self.assertEqual(str(zone_for("ID", 46.4, -117.0)), "America/Los_Angeles")   # Lewiston


class PlacesTests(unittest.TestCase):
    def test_build_and_lookup(self):
        data = build_places(GAZ)
        self.assertIn("NC|hickory", data)
        self.assertIn("MO|st louis", data)
        self.assertIn("TN|nashville", data)
        self.assertNotIn("AK|anchorage", data)                       # not lower 48
        with tempfile.TemporaryDirectory() as d:
            pf = Path(d) / "places.json"
            pf.write_text(__import__("json").dumps(data))
            places = Places(pf)
            self.assertEqual(places.city("Saint Louis", "MO"), (38.6357, -90.24458))
            self.assertEqual(places.state_at(35.7, -81.3), "NC")
            self.assertEqual(places.state_at(33.9, -118.0), "CA")


class CensusTests(unittest.TestCase):
    def test_parse(self):
        text = ('"0","1960 US-70 SE, Hickory, NC, 28602","Match","Exact","1960 US-70 SE, HICKORY, NC, 28602",'
                '"-81.30,35.72","1","L"\n"1","nowhere, X, NC, ","No_Match"\n')
        self.assertEqual(parse_census(text), {"0": (35.72, -81.30)})

    def test_body_has_rows(self):
        body, boundary = usgeo.census_body([("0", "1 Main St", "Hickory", "NC", "")])
        self.assertIn(b"Public_AR_Current", body)
        self.assertIn(b"0,1 Main St,Hickory,NC,", body)


class GeocoderTests(unittest.TestCase):
    def test_order_and_cache(self):
        with tempfile.TemporaryDirectory() as d:
            pf = Path(d) / "places.json"
            pf.write_text(__import__("json").dumps(build_places(GAZ)))
            g = Geocoder(Path(d) / "geo.json", Places(pf), "test", nominatim_budget=5)
            census = mock.patch.object(g, "_census", return_value={
                "Shop, 1960 US-70 SE, Hickory, NC 28602": (35.72, -81.30)})
            nomi = mock.patch.object(g, "_nominatim", side_effect=lambda t, p: (33.65, -117.74, "CA", "poi")
                                     if "Spectrum" in t else None)
            with census, nomi:
                r = g.locate_many(["Shop, 1960 US-70 SE, Hickory, NC 28602", "Irvine Spectrum, Irvine, CA",
                                   "Hickory, NC", "Somewhere Raceway, Nowhere, ZZ"])
            self.assertEqual(r["Shop, 1960 US-70 SE, Hickory, NC 28602"][2:], ("NC", "street"))
            self.assertEqual(r["Irvine Spectrum, Irvine, CA"][2:], ("CA", "poi"))
            self.assertEqual(r["Hickory, NC"][2:], ("NC", "city"))
            self.assertIsNone(r["Somewhere Raceway, Nowhere, ZZ"])
            g.save()
            g2 = Geocoder(Path(d) / "geo.json", Places(pf), "test", nominatim_budget=0)
            self.assertEqual(g2.locate("Irvine Spectrum, Irvine, CA")[2], "CA")
            self.assertEqual(g2.stats["cache"], 1)

    def test_old_misses_are_retried(self):
        with tempfile.TemporaryDirectory() as d:
            geo = Path(d) / "geo.json"
            today = __import__("datetime").date.today().isoformat()
            geo.write_text(__import__("json").dumps({"old miss": ["miss", today], "new miss": ["miss", today, usgeo.PARSER_VERSION]}))
            g = Geocoder(geo, Places(Path(d) / "none.json"), "test", nominatim_budget=0)
            self.assertEqual(g._cached("old miss"), "absent")        # written by an older parser → try again
            self.assertIsNone(g._cached("new miss"))


if __name__ == "__main__":
    unittest.main()
