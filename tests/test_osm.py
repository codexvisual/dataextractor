import json
import os

import httpx
import respx

from extractor.http import HttpClient
from extractor.ratelimit import RateLimiter
from extractor.sources.osm import OSMSource

FIX = os.path.join(os.path.dirname(__file__), "fixtures")


class FC:
    def __init__(self):
        self.t = 0.0
        self.sleeps = []

    def now(self):
        return self.t

    def sleep(self, s):
        self.sleeps.append(s)
        self.t += s


def make_source(tmp_db, clock):
    from extractor.config import DEFAULT_PROFILE

    lim = RateLimiter(
        profile={
            "osm_nominatim": DEFAULT_PROFILE["osm_nominatim"],
            "osm_overpass": DEFAULT_PROFILE["osm_overpass"],
        },
        clock=clock.now,
        sleeper=clock.sleep,
        db_path=tmp_db,
    )
    http = HttpClient()
    return OSMSource(http=http, limiter=lim, db_path=tmp_db, region="BD"), lim


@respx.mock
def test_geocode_cached(tmp_db):
    clock = FC()
    src, _lim = make_source(tmp_db, clock)
    nom = json.load(open(os.path.join(FIX, "nominatim_response.json")))
    respx.get("https://nominatim.openstreetmap.org/search").mock(
        return_value=httpx.Response(200, json=nom)
    )
    overpass = json.load(open(os.path.join(FIX, "overpass_response.json")))
    respx.post("https://overpass-api.de/api/interpreter").mock(
        return_value=httpx.Response(200, json=overpass)
    )

    t1 = __import__("extractor.models", fromlist=["Task"]).Task(
        keyword="dentist", location="Dhaka", source="osm"
    )
    src.run(t1)
    # second call should not hit nominatim network (cached)
    # count calls
    respx.calls.call_count if hasattr(respx, "calls") else 0
    t2 = __import__("extractor.models", fromlist=["Task"]).Task(
        keyword="doctor", location="Dhaka", source="osm"
    )
    src.run(t2)
    # At least geocode cached; nominatim GET count should remain 1
    nom_calls = [c for c in respx.calls if "nominatim" in str(c.request.url)]
    assert len(nom_calls) == 1


@respx.mock
def test_overpass_query_mapped_and_unmapped(tmp_db):
    clock = FC()
    src, _lim = make_source(tmp_db, clock)
    nom = json.load(open(os.path.join(FIX, "nominatim_response.json")))
    respx.get("https://nominatim.openstreetmap.org/search").mock(
        return_value=httpx.Response(200, json=nom)
    )
    overpass = json.load(open(os.path.join(FIX, "overpass_response.json")))
    route = respx.post("https://overpass-api.de/api/interpreter").mock(
        return_value=httpx.Response(200, json=overpass)
    )
    task = __import__("extractor.models", fromlist=["Task"]).Task(
        keyword="dentist", location="Dhaka", source="osm"
    )
    records = src.run(task)
    assert len(records) == 2
    assert records[1].name == "No Contact Clinic"  # no contact data handled
    # query contains amenity=dentist
    req_body = route.calls[0].request.content.decode()
    assert "amenity" in req_body and "dentist" in req_body


@respx.mock
def test_records_no_contact(tmp_db):
    clock = FC()
    src, _lim = make_source(tmp_db, clock)
    nom = json.load(open(os.path.join(FIX, "nominatim_response.json")))
    respx.get("https://nominatim.openstreetmap.org/search").mock(
        return_value=httpx.Response(200, json=nom)
    )
    overpass = json.load(open(os.path.join(FIX, "overpass_response.json")))
    respx.post("https://overpass-api.de/api/interpreter").mock(
        return_value=httpx.Response(200, json=overpass)
    )
    task = __import__("extractor.models", fromlist=["Task"]).Task(
        keyword="dentist", location="Dhaka", source="osm"
    )
    records = src.run(task)
    no_contact = next(r for r in records if r.name == "No Contact Clinic")
    assert no_contact.phone == "" and no_contact.email == ""
