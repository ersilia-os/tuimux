"""Capacity: each computer's CPU, RAM and GPU on its header row."""

from helpers import _BOX, _OPEN_IN, _app_with, _cell_text, _live, _row_named

from tuimux import capacity, theme

_LINUX_CAPACITY = """CPU|16|5.60
MEM|41984|65536
GPU|NVIDIA A100-SXM4-40GB|80|12288|40960
"""


def _header(rows, host):
    return next(c for c, m in rows if m["host"] == host and m["session"] is None)


def test_capacity_reads_linux_and_mac_records():
    cap = capacity.parse(_LINUX_CAPACITY + "junk\nGPU|broken\n")
    assert (cap["cores"], cap["load"], cap["mem_total"]) == (16, 5.6, 65536)
    assert cap["gpus"] == [
        {
            "name": "NVIDIA A100-SXM4-40GB",
            "util": 80.0,
            "used": 12288.0,
            "total": 40960.0,
        }
    ]
    mac = capacity.parse("CPU|10|7,94\nMEM|10583|16384\nCHIP|Apple M2 Pro\n")
    assert mac["load"] == 7.94 and mac["chip"] == "Apple M2 Pro" and not mac["gpus"]
    assert capacity.parse("") is None and capacity.parse(None) is None


def _capacity_text(records):
    return _cell_text(capacity.cell(capacity.parse(records)))


def test_capacity_cell_says_how_big_and_how_busy_a_computer_is():
    assert _capacity_text(_LINUX_CAPACITY) == "16c 35% · 64G 64% · A100 80%"
    mac = "CPU|10|7.94\nMEM|10583|16384\nCHIP|Apple M2 Pro\n"
    assert _capacity_text(mac) == "10c 79% · 16G 65% · M2 Pro"
    # an Intel Mac names no GPU; a Linux box without nvidia-smi has none either
    assert _capacity_text("CPU|8|1\nCHIP|Intel(R) Core(TM) i7\n") == "8c 12%"
    # a card whose memory is taken is busy, even while it computes nothing
    assert _capacity_text("GPU|Tesla T4|0|14000|15360\n") == "T4 91%"
    # several cards: how many, and how many nobody is using
    many = "GPU|NVIDIA RTX A6000|0|300|49140\nGPU|NVIDIA RTX A6000|97|40000|49140\n"
    assert _capacity_text(many) == "2×A6000 1 free"
    assert _capacity_text(many + "GPU|Tesla T4|0|0|15360\n") == "3 gpus 2 free"
    assert capacity.cell(None) == ()


def test_capacity_cell_drops_the_gpu_model_to_fit_its_column():
    width = theme.SESSION_WIDTHS["capacity"]
    big = "CPU|128|128\nMEM|500000|524288\n"
    cards = "GPU|NVIDIA RTX A6000|0|0|49140\n" * 8
    assert _capacity_text(big + cards) == "128c 100% · 512G 95% · 8/8 free"
    one = "GPU|NVIDIA GeForce RTX 3090 Ti|100|24000|24564\n"
    assert _capacity_text(big + one) == "128c 100% · 512G 95% · gpu 100%"
    # the usual cases keep it
    usual = "CPU|64|59\nMEM|31000|524288\n" + cards[: len(cards) // 2]
    assert _capacity_text(usual) == "64c 92% · 512G 6% · 4×A6000 4 free"
    assert len(_capacity_text(usual)) <= width
    # a narrow window's column: the GPU goes, the rest stays whole
    narrow = capacity.cell(capacity.parse(usual), 18)
    assert _cell_text(narrow) == "64c 92% · 512G 6%"


def test_capacity_parts_turn_amber_one_by_one():
    amber = lambda records: [
        text
        for text, style in capacity.cell(capacity.parse(records))
        if theme.AMBER in style
    ]
    assert amber(_LINUX_CAPACITY) == []
    full_ram = "CPU|16|2\nMEM|60000|65536\nGPU|NVIDIA A100|10|9000|40960\n"
    assert amber(full_ram) == ["64G 92%"]
    assert amber("CPU|16|15\nGPU|NVIDIA A100|10|39000|40960\n") == [
        "16c 94%",
        "A100 95%",
    ]
    busy = "GPU|NVIDIA A100|50|9000|40960\nGPU|NVIDIA A100|0|9000|40960\n"
    assert amber(busy) == ["2×A100 0 free"]  # no card is free


def test_capacity_has_its_own_column_on_a_reachable_header():
    a = _app_with([_live("s")])
    a._capacity = {"box": capacity.parse(_LINUX_CAPACITY)}
    col = theme._COLS.index("capacity")
    hdr = _header(a._view(), "box")
    assert _cell_text(hdr[col]) == "16c 35% · 64G 64% · A100 80%"
    # the columns named for something else stay blank on the header
    assert [_cell_text(hdr[theme._COLS.index(c)]) for c in ("folder", "tabs")] == [
        ""
    ] * 2
    assert _cell_text(hdr[_OPEN_IN]) == ""
    # a session row says nothing about the computer
    assert _cell_text(_row_named(a._view(), "s")[col]) == ""
    # remembered from the last launch and not re-probed yet: nothing to show
    a._results[("box", "u")]["stale"] = True
    assert _cell_text(_header(a._view(), "box")[col]) == ""


def test_capacity_is_read_on_its_own_slower_cadence():
    a = _app_with([])
    a._probe_one = lambda h, key: None
    a._render = lambda: None
    a._scan_windows = lambda: None
    read = []
    a._capacity_one = lambda host, login: read.append((host, login))
    a._kick([_BOX])
    a._probing.clear()
    a._kick([_BOX])  # a read is in flight: not started twice
    assert read == [("box", "u")]
    asked = []
    a._request_render = lambda: None
    orig = capacity.host_read
    capacity.host_read = lambda *x: asked.append(x) or _LINUX_CAPACITY
    try:
        a._got_capacity("box", capacity.fetch("box", "u"))
    finally:
        capacity.host_read = orig
    assert asked == [("capacity", "box", "u")] and a._capacity["box"]["cores"] == 16
    a._probing.clear()
    a._kick([_BOX])  # landed, but CAPACITY_EVERY hasn't passed
    assert read == [("box", "u")]
    a._last_capacity["box"] -= capacity.CAPACITY_EVERY + 1
    a._probing.clear()
    a._kick([_BOX])
    assert len(read) == 2
    # the computer drops off: its old figures go with it
    a._results[("box", "u")] = {"reachable": False, "busy": False}
    a._kick([_BOX])
    assert "box" not in a._capacity
