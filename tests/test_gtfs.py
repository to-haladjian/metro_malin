import zipfile

import pytest

from metro_malin.data.gtfs import build_metro_tables, line_sort_key


def write_gtfs(path, stops_extra: str = ""):
    """Tiny feed: metro lines 1 and 7B share station 100; a bus line also stops there."""
    files = {
        "routes.txt": "route_id,route_short_name,route_type\nM1,1,1\nM7B,7B,1\nB1,38,3\n",
        "trips.txt": "route_id,service_id,trip_id,direction_id\nM1,S,t1,0\nM7B,S,t2,0\nB1,S,t3,0\n",
        "stop_times.txt": (
            "trip_id,arrival_time,departure_time,stop_id,stop_sequence\n"
            "t1,08:00:00,08:00:30,IDFM:p1,1\nt1,08:02:00,08:02:30,IDFM:p2,2\n"
            "t2,09:00:00,09:00:30,IDFM:p3,1\nt2,09:03:00,09:03:30,IDFM:p4,2\n"
            "t3,10:00:00,10:00:00,IDFM:p9,1\n"
        ),
        "stops.txt": (
            "stop_id,stop_name,stop_lat,stop_lon,parent_station\n"
            "IDFM:100,Châtelet,48.858,2.348,\nIDFM:200,Hôtel de Ville,48.857,2.352,\n"
            "IDFM:300,Botzaris,48.879,2.389,\n"
            "IDFM:p1,Châtelet,48.858,2.348,IDFM:100\nIDFM:p2,Hôtel de Ville,48.857,2.352,IDFM:200\n"
            "IDFM:p3,Châtelet,48.858,2.348,IDFM:100\nIDFM:p4,Botzaris,48.879,2.389,IDFM:300\n"
            "IDFM:p9,Châtelet bus,48.858,2.348,IDFM:100\n" + stops_extra
        ),
    }
    with zipfile.ZipFile(path, "w") as zf:
        for name, content in files.items():
            zf.writestr(name, content)
    return path


def test_build_metro_tables(tmp_path):
    stations, stop_times = build_metro_tables(write_gtfs(tmp_path / "gtfs.zip"))

    by_id = stations.set_index("zdc_id")
    assert sorted(by_id.index) == [100, 200, 300]
    assert by_id.loc[100, "lines"] == "1|7B" and by_id.loc[100, "n_lines"] == 2
    assert by_id.loc[100, "name"] == "Châtelet" and by_id.loc[100, "lat"] == pytest.approx(48.858)
    assert set(stop_times["trip_id"]) == {"t1", "t2"}  # the bus trip is filtered out
    assert set(stop_times.columns) >= {"line", "zdc_id", "stop_sequence", "route_id"}


def test_build_metro_tables_rejects_platforms_without_station(tmp_path):
    path = write_gtfs(tmp_path / "gtfs.zip")
    with zipfile.ZipFile(path) as zf:
        content = {n: zf.read(n).decode() for n in zf.namelist()}
    platform = "IDFM:p4,Botzaris,48.879,2.389,"
    content["stops.txt"] = content["stops.txt"].replace(platform + "IDFM:300", platform)
    with zipfile.ZipFile(path, "w") as zf:
        for name, text in content.items():
            zf.writestr(name, text)
    with pytest.raises(ValueError, match="without an IDFM parent station"):
        build_metro_tables(path)


def test_line_sort_key_is_natural():
    assert sorted(["14", "3B", "1", "7B", "3", "10"], key=line_sort_key) == ["1", "3", "3B", "7B", "10", "14"]
