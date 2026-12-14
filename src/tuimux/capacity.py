"""How big and how loaded each computer is: the CPU · RAM · GPU column."""

from .config import setting
from .hosts import host_read
from .theme import AMBER, SESSION_WIDTHS

# How often (seconds) to re-read a computer's CPU, RAM and GPU. Slower than the
# session probe on purpose: nvidia-smi can take a second on a busy GPU box.
CAPACITY_EVERY = float(setting("TUIMUX_CAPACITY_EVERY", "15"))
_FULL = 0.9  # at or above this share, a figure turns amber
_FREE = 0.05  # a GPU under this utilisation and memory share counts as free
_WIDTH = SESSION_WIDTHS["capacity"]
_SEP = (" · ", "dim")
# words of an nvidia-smi name that say nothing about which card it is
_GPU_NOISE = {"NVIDIA", "GeForce", "Tesla", "Quadro", "RTX", "GTX"}
_GPU_SUFFIX = {"Ti", "SUPER"}


def _num(text, default=None):
    """A number from the engine; `default` (if given) replaces an unreadable one."""
    try:
        return float(text.strip().replace(",", "."))  # some locales print 1,5
    except ValueError:
        if default is None:
            raise
        return default


def parse(text):
    """Read the engine's capacity records.

    Parameters
    ----------
    text : str or None
        The ``capacity`` script's output: ``CPU|``, ``MEM|``, ``GPU|`` and
        ``CHIP|`` lines.

    Returns
    -------
    dict or None
        ``cores``, ``load`` (1-minute), ``mem_used`` and ``mem_total`` (MiB),
        ``gpus`` (dicts of ``name``, ``util``, ``used``, ``total``) and
        ``chip``; None if no record could be read.
    """
    cap = {
        "cores": 0,
        "load": 0.0,
        "mem_used": 0,
        "mem_total": 0,
        "gpus": [],
        "chip": "",
    }
    seen = False
    for ln in (text or "").splitlines():
        p = ln.strip().split("|")
        try:
            if p[0] == "CPU":
                cap["cores"], cap["load"] = int(p[1]), _num(p[2])
            elif p[0] == "MEM":
                cap["mem_used"], cap["mem_total"] = int(p[1]), int(p[2])
            elif p[0] == "GPU":
                # a card may answer "[N/A]" for a figure: count that as zero
                gpu = {"name": p[1].strip(), "util": _num(p[2], 0.0)}
                gpu["used"], gpu["total"] = _num(p[3], 0.0), _num(p[4], 0.0)
                cap["gpus"].append(gpu)
            elif p[0] == "CHIP":
                cap["chip"] = p[1].strip()
            else:
                continue
        except (IndexError, ValueError):
            continue
        seen = True
    return cap if seen else None


def fetch(host, login):
    """Read one computer's capacity over its shell.

    Parameters
    ----------
    host, login : str
        The machine, and the SSH user to read as.

    Returns
    -------
    dict or None
        See `parse`; None if the computer couldn't be reached.
    """
    return parse(host_read("capacity", host, login))


def _style(hot):
    return AMBER if hot else "dim"


def _gb(mib):
    return round(mib / 1024)


def _cpu_part(cap):
    if not cap["cores"]:
        return None
    busy = cap["load"] / cap["cores"]  # load average: can pass 100%
    return (f"{cap['cores']}c {round(busy * 100)}%", _style(busy >= _FULL))


def _ram_part(cap):
    used, total = cap["mem_used"], cap["mem_total"]
    if not total:
        return None
    return (
        f"{_gb(total)}G {round(used / total * 100)}%",
        _style(used / total >= _FULL),
    )


def _gpu_model(name):
    """A short model name: "NVIDIA A100-SXM4-40GB" → "A100"."""
    words = [w for w in name.split() if w not in _GPU_NOISE] or [name]
    model = words[0].split("-")[0]
    if len(words) > 1 and words[1] in _GPU_SUFFIX:
        model += " " + words[1]
    return model


def _gpu_part(cap, short=False):
    """The GPU part; `short` leaves the model out, for a cell that's too full."""
    gpus = cap["gpus"]
    if not gpus:
        # Apple Silicon: the chip is the GPU; its live use needs sudo to read
        chip = cap["chip"]
        return (chip[6:], "dim") if chip.startswith("Apple ") else None
    # a card is as busy as the fuller of its compute and its memory: one whose
    # memory is taken has no room, even while it computes nothing
    busy = [
        max(g["util"] / 100, g["used"] / g["total"] if g["total"] else 0.0)
        for g in gpus
    ]
    models = {_gpu_model(g["name"]) for g in gpus}
    if len(gpus) > 1:
        free = sum(1 for b in busy if b < _FREE)
        if short:
            return (f"{free}/{len(gpus)} free", _style(free == 0))
        what = (
            f"{len(gpus)}×{models.pop()}" if len(models) == 1 else f"{len(gpus)} gpus"
        )
        return (f"{what} {free} free", _style(free == 0))
    name = "gpu" if short else models.pop()
    return (f"{name} {round(busy[0] * 100)}%", _style(busy[0] >= _FULL))


def cell(cap, width=_WIDTH):
    """The CPU · RAM · GPU cell for one computer's header row.

    Parameters
    ----------
    cap : dict or None
        A computer's capacity, from `parse`.
    width : int
        The column's width: a GPU's model, then the GPU itself, is left out
        of a cell that would not fit.

    Returns
    -------
    tuple
        ``(text, style)`` segments: how big and how busy each of the three is
        ("16c 35% · 64G 64% · A100 80%"), each amber when nearly full. A figure
        that isn't known is left out; empty when none is.
    """
    if not cap:
        return ()
    for gpu in (_gpu_part(cap, False), _gpu_part(cap, True), None):
        parts = [p for p in (_cpu_part(cap), _ram_part(cap), gpu) if p]
        if sum(len(t) for t, _ in parts) + len(_SEP[0]) * (len(parts) - 1) <= width:
            break
    out = []
    for part in parts:
        out += [_SEP, part] if out else [part]
    return tuple(out)
