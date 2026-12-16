import io
import json
import os

from scrape_progress import Progress
import scrape_sites as ss
import scrape_dotproperty as sdp
from scrape_sites import dd_land_sqwa, dd_jobs, dd_parse, site_paths


class FakeClock:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t


class TTY(io.StringIO):
    def isatty(self):
        return True


# ---------------------------------------------------------------- Progress

def test_known_totals_percent_and_job_counter():
    p = Progress("ddproperty", 2, stream=io.StringIO(), clock=FakeClock())
    p.start_job("ขายที่ดิน/กรุงเทพ-th10", 10)
    for n in range(1, 6):
        p.page_done(n * 20)
    line = p.render()
    assert "งาน 1/2" in line
    assert "25%" in line
    assert "หน้า 5/10" in line
    assert "100 รายการ" in line


def test_known_totals_across_finished_and_current_job():
    p = Progress("ddproperty", 2, stream=io.StringIO(), clock=FakeClock())
    p.start_job("a", 10)
    for n in range(10):
        p.page_done(n)
    p.job_done()
    p.start_job("b", 30)
    line = p.render()
    # done 10 of projected 10 + 20 (avg of the two known jobs covers the rest)
    assert "งาน 2/2" in line
    assert "25%" in line


def test_unknown_totals_fall_back_to_job_fraction():
    p = Progress("hipflat", 4, stream=io.StringIO(), clock=FakeClock())
    p.start_job("a", None)
    for n in range(3):
        p.page_done(n)
    p.job_done()
    p.start_job("b", None)
    line = p.render()
    assert "งาน 2/4" in line
    assert "25%" in line


def test_non_tty_writes_lines_and_throttles():
    clock = FakeClock()
    s = io.StringIO()
    p = Progress("baania", 1, stream=s, clock=clock)
    p.start_job("j", None)              # t=0: first write
    for i in range(5):                  # t=1..5: inside the 10 s throttle
        clock.t += 1
        p.page_done(i)
    assert s.getvalue().count("\n") == 1
    clock.t = 11
    p.page_done(9)                      # t=11: allowed again
    assert s.getvalue().count("\n") == 2
    p.close()                           # close always writes the final line
    assert s.getvalue().count("\n") == 3
    assert "\r" not in s.getvalue()


def test_tty_uses_carriage_return_in_place():
    s = TTY()
    p = Progress("dotproperty", 1, stream=s, clock=FakeClock())
    p.start_job("j", 5)
    p.page_done(1)
    out = s.getvalue()
    assert "\r" in out
    assert "\n" not in out


def test_rate_counts_pages_in_last_minute():
    clock = FakeClock()
    p = Progress("ddproperty", 1, stream=io.StringIO(), clock=clock)
    p.start_job("j", 100)
    for t in (0, 1, 2):
        clock.t = t
        p.page_done(0)
    clock.t = 2
    assert "| 90/นาที" in p.render()   # 3 pages in a 2 s window
    clock.t = 100
    assert "| 0/นาที" in p.render()    # all pages older than 60 s


# ------------------------------------------------------------ ddproperty

def test_dd_land_sqwa_cases():
    assert dd_land_sqwa("332 ตร.ม. (land)") == 83.0
    assert dd_land_sqwa("2,636 ตร.ม. (land)") == 659.0
    assert dd_land_sqwa("687 ตร.ม.") is None
    assert dd_land_sqwa("1 ไร่ (land)") == 400.0
    assert dd_land_sqwa("50 ตร.ว. (land)") == 50.0
    assert dd_land_sqwa(None) is None


def test_dd_jobs_one_per_type_and_province():
    jobs = dd_jobs()
    keys = [k for k, _ in jobs]
    assert len(jobs) == 24
    assert "ขายที่ดิน/กรุงเทพ-th10" in keys
    url = dict(jobs)["ขายที่ดิน/กรุงเทพ-th10"]
    assert url == "https://www.ddproperty.com/ขายที่ดิน/ในกรุงเทพ-th10?page={page}"


def _dd_html(items):
    data = {"props": {"pageProps": {"pageData": {"data": {
        "paginationData": {"totalPages": 3},
        "listingsData": items}}}}}
    return ('<html><script id="__NEXT_DATA__" type="application/json">'
            + json.dumps(data, ensure_ascii=False) + "</script></html>")


def test_dd_parse_fills_land_sqwa_and_area_text():
    items = [
        {"listingData": {"id": 1, "typeCode": "SALE", "url": "u1", "localizedTitle": "t1",
                         "floorArea": None, "area": {"localeStringValue": "332 ตร.ม. (land)"},
                         "property": {"subTypeText": "บ้านเดี่ยว"}, "price": {"value": 5000000}}},
        {"listingData": {"id": 2, "typeCode": "SALE", "url": "u2", "localizedTitle": "t2",
                         "floorArea": 687, "area": {"localeStringValue": "687 ตร.ม."},
                         "property": {"subTypeText": "คอนโด"}, "price": {"value": 1}}},
    ]
    rows = dd_parse(_dd_html(items), "ขายที่ดิน/กรุงเทพ-th10", 1)
    assert rows[0]["land_sqwa"] == 83.0
    assert rows[0]["area_text"] == "332 ตร.ม. (land)"
    assert rows[0]["area_sqm"] is None
    assert rows[1]["land_sqwa"] is None
    assert rows[1]["area_text"] == "687 ตร.ม."
    assert rows[1]["area_sqm"] == 687


# ------------------------------------------------------------ out-dir wiring

def test_site_paths_inside_out_dir_scrape_sites(tmp_path):
    raw, done, csv = site_paths("ddproperty", str(tmp_path))
    assert os.path.dirname(raw) == str(tmp_path)
    assert os.path.dirname(done) == str(tmp_path)
    assert os.path.dirname(csv) == str(tmp_path)
    assert os.path.basename(csv) == "ddproperty_listings.csv"


def test_site_paths_inside_out_dir_dotproperty(tmp_path):
    raw, done, csv = sdp.site_paths("dotproperty", str(tmp_path))
    for f in (raw, done, csv):
        assert os.path.dirname(f) == str(tmp_path)
