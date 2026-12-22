#!/usr/bin/env python3
"""Measure reSID's filter and fit the reference model's parameters to it.

One, two or three voices play through reSID's filter (`oracle_resid filter`:
clocked every cycle, band-limited to the codec rate), for a grid of cutoffs,
three resonances and each of the low-pass, band-pass and high-pass outputs. The
same voices routed past the filter give the filter path's response as the mixer
sees it: its magnitude from the two power spectra, its sign and phase from the
cross-spectrum. The 6581's cutoff depends on what goes through it, so
  - the voices play what music does, saw and pulse notes at changing pitches
    (with noise, which has less in the passband, the fit is off by an octave
    around fc 700 and high resonance);
  - it is measured at two levels, sustain 15 and 8;
  - it is measured for each number of routed voices, and gets a set of
    parameters for each number.
The 8580 is linear and gets one set.

The model is the DSP's (src/ref/sid_ref.c): a TPT state-variable filter with
g = tan(pi f0 / fs) and damping k, and for each output of the chip a mix of the
model's three:

    out[mode] = wl * lp + wb * bp + wh * hp
    lp = 1/D  bp = s/D  hp = s^2/D    D = s^2 + k s + 1    s = j tan(pi f / fs) / g

The mix makes up for the bilinear transform, whose low-pass and band-pass fall
to zero at half the codec rate, and for the 6581's imperfect outputs. The
damping is k = kb(fc) + ka(fc) * s(res), with s from fits over all resonances at
a few cutoffs, 1 at resonance 0 and 0 at 15. The weights are fitted at three
resonances, 0, 8 and 15, and interpolated along s between them: a resonant 6581
filter distorts, which fills the band far above a low cutoff, and one without
resonance does not.

The level of the silent chip is measured too (`oracle_resid dc`), for every
routing and mode: how far the output moves per step of the volume.

Writes tools/ref/filter_fit_<model>.txt, filter_q_<model>.txt (res s) and
filter_dc_<model>.txt;
tools/ref/gen_filter_tables.py turns them into src/ref/filter_tables.h.

  filter_fit.py [--build build/ref] [--jobs 12] [6581] [8580]      about eight minutes
"""
import argparse
import os
import subprocess
import numpy as np
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
from scipy.optimize import least_squares
from scipy.signal import csd, welch

FS = 25175000.0 / 512
CYCLES = 3_000_000
NPERSEG = 4096
FC_GRID = [0, 16, 32, 64, 128, 256] + list(range(320, 1025, 32)) + list(range(1088, 1985, 64)) + [2047]
RES_FIT = (0, 8, 15)
RES_FCS = {"6581": (500, 1200, 1800), "8580": (300, 900, 1500)}
VOICES = {"6581": (1, 2, 3), "8580": (1,)}
SUSTAIN = {"6581": (15, 8), "8580": (15,)}
MODES = (1, 2, 4)
OWN = {1: 0, 2: 1, 4: 2}    # the model's output that is the chip's
G_MAX = 3.95                # tan() stays below 4 for the Q21 words (f0 up to 20.6 kHz)
K_MAX = 3.95                # k/4 is a Q23 word
W_MAX = (1.9, 0.45, 0.96,   # weights of the low-pass, the band-pass and the high-pass output: a weight / 2 is a
         0.9, 1.5, 0.96,    # Q23 word, and so is the sum of the selected modes' (gen_filter_tables.py checks)
         0.01, 0.01, 0.1)
W_MIN = (-1.9, -0.45, -0.1,
         -0.02, -0.1, -0.05,    # (a small weight of either sign can fit equally well; the sign must not change
         -0.9, -1.5, -1.95)     # between two cutoffs, where the interpolated weight would vanish)
PHASE = 0.35                # a phase error of a radian weighs this much of 8.7 dB
TIE = 1.5                   # dB of error for a parameter that moves by one from the last cutoff's,
TIE_NODE = 4.0              # and for a weight that differs by one between two resonances

BANDS = np.geomspace(70, 18000, 48)
EDGES = [(max(1, int(f * 2 ** -0.08 / FS * NPERSEG)), int(f * 2 ** 0.08 / FS * NPERSEG) + 1) for f in BANDS]
W0 = np.tan(np.pi * BANDS / FS)


class Chip:
    """reSID's responses, kept in the build directory."""

    def __init__(self, build, model, jobs):
        self.exe, self.model, self.jobs = os.path.join(build, "oracle_resid"), model, jobs
        self.dir = os.path.join(build, "filt", "fit")
        os.makedirs(self.dir, exist_ok=True)
        self.dry = {}

    def play(self, fc, res, filt, mode, voices, sustain):
        name = os.path.join(self.dir, f"{self.model}_{fc}_{res}_{filt}_{mode}_{voices}_{sustain}.f32")
        subprocess.run([self.exe, "filter", self.model] + [str(v) for v in (fc, res, filt, mode, voices, sustain, CYCLES)]
                       + [name], check=True)
        x = np.fromfile(name, np.float32).astype(np.float64)
        os.remove(name)
        return x - x.mean()

    def direct(self, voices, sustain):
        if (voices, sustain) not in self.dry:
            x = self.play(0, 0, 0, 0, voices, sustain)
            self.dry[voices, sustain] = x, welch(x, FS, nperseg=NPERSEG)[1]
        return self.dry[voices, sustain]

    def response(self, case):
        fc, res, mode, voices, sustain = case
        kept = os.path.join(self.dir, f"{self.model}_{fc}_{res}_{mode}_{voices}_{sustain}.npy")
        if not os.path.exists(kept):
            dry, power = self.direct(voices, sustain)
            wet = self.play(fc, res, (1 << voices) - 1, mode, voices, sustain)
            cross = csd(dry, wet, FS, nperseg=NPERSEG)[1]
            level = welch(wet, FS, nperseg=NPERSEG)[1]
            np.save(kept, np.array([np.sqrt(level[a:b].sum() / power[a:b].sum()) * np.exp(1j * np.angle(cross[a:b].sum()))
                                    for a, b in EDGES]))
        return np.load(kept)

    def measure(self, voices, cutoffs, resonances):
        """{fc: [(res, mode, response)]} over the levels."""
        for s in SUSTAIN[self.model]:
            self.direct(voices, s)
        cases = [(fc, r, m, voices, s) for fc in cutoffs for r in resonances for m in MODES for s in SUSTAIN[self.model]]
        with ThreadPoolExecutor(self.jobs) as pool:
            got = list(pool.map(self.response, cases))
        out = {}
        for (fc, r, m, _, _), h in zip(cases, got):
            out.setdefault(fc, []).append((r, m, h))
        return out


def outputs(g, k):
    s = 1j * W0 / g
    d = s * s + k * s + 1
    return np.array([1 / d, s / d, s * s / d])


def weight(h):
    """What lies 45 dB below the output's peak, or 65 below the voice, hardly counts."""
    level = 20 * np.log10(np.abs(h) + 1e-9)
    return np.clip((level - (max(level.max(), -20.0) - 45)) / 15, 0.03, 1)


def error_db(model, chip):
    w = weight(chip)
    e = 20 * np.log10(np.abs(model / chip) + 1e-9)
    return np.sqrt((w * e * e).sum() / w.sum())


class Shape:
    """What the parameters after log(g) mean: damping[res] turns the first few into k,
    and node[res] says which nine weights a resonance uses."""

    def __init__(self, damping, node):
        self.damping, self.node = damping, node
        self.count = len(next(iter(damping.values())))
        self.size = 1 + self.count + 9 * (max(node.values()) + 1)

    def k(self, p, res):
        return min(self.damping[res] @ p[1:1 + self.count], K_MAX)

    def at(self, res, mode):
        return 1 + self.count + 9 * self.node[res] + 3 * OWN[mode]

    def response(self, p, res, mode):
        i = self.at(res, mode)
        return p[i:i + 3] @ outputs(np.exp(p[0]), self.k(p, res))


def fit(targets, shape, prior=None, only_g=False):
    """The parameters for one cutoff; only_g keeps the prior's damping and weights."""
    nk, n = shape.count, shape.size
    nodes = (n - 1 - nk) // 9
    tie = TIE * np.sqrt(len(BANDS))
    steps = np.zeros((9 * (nodes - 1), n))                      # from one resonance's weights to the next's
    for j in range(len(steps)):
        steps[j, 1 + nk + j], steps[j, 1 + nk + j + 9] = -1, 1
    steps *= TIE_NODE * np.sqrt(len(BANDS))

    def evaluate(p, slopes):
        """The errors, or their derivatives."""
        out = []
        for res, mode, chip in targets:
            g, k, i = np.exp(p[0]), shape.k(p, res), shape.at(res, mode)
            s = 1j * W0 / g
            d = s * s + k * s + 1
            base = np.array([1 / d, s / d, s * s / d])
            mix = p[i:i + 3] @ base + 1e-12
            scale = 8.686 * weight(chip) * (1.4 if mode == 1 else 1.0)      # (the low-pass is the common mode in music)
            if slopes:
                e = np.zeros((n, len(BANDS)), complex)
                e[0] = (2 * s * s + k * s) / d - (p[i + 1] * base[1] + 2 * p[i + 2] * base[2]) / mix
                if k < K_MAX:
                    e[1:1 + nk] = np.outer(shape.damping[res], -s / d)
                e[i:i + 3] = base / mix
            else:
                e = np.log(mix / chip)
            out += [(e * scale).real.T, (PHASE * e * scale).imag.T]
        out.append(steps if slopes else steps @ p)
        if prior is not None:
            out.append(tie * np.eye(n) if slopes else tie * (p - prior))
        return np.concatenate(out)

    if only_g:
        g = min(np.linspace(np.log(2e-4), prior[0], 400),
                key=lambda x: (evaluate(np.concatenate([[x], prior[1:]]), False) ** 2).sum())
        return np.concatenate([[g], prior[1:]])
    lo = np.concatenate([[np.log(2e-3)], np.full(nk, 0.02), np.tile(W_MIN, nodes)])
    hi = np.concatenate([[np.log(G_MAX)], np.full(nk, K_MAX), np.tile(W_MAX, nodes)])
    starts = [] if prior is None else [prior]
    for g in (0.02, 0.1, 0.4, 1.2):
        starts.append(np.concatenate([[np.log(g)], np.full(nk, 0.9), [-1, 0, 0, 0, 1, 0, 0, 0, -0.8] * nodes]))
    best = min((least_squares(evaluate, np.clip(s, lo + 1e-6, hi - 1e-6), jac=lambda p, _: evaluate(p, True),
                              args=(False,), bounds=(lo, hi), max_nfev=120) for s in starts), key=lambda r: r.cost)
    return best.x


def fit_voices(args):
    """All cutoffs for one number of voices, from the top down, each tied loosely to the last."""
    model, voices, responses, s = args
    shape = Shape({r: np.array([s[r], 1.0]) for r in RES_FIT}, {r: i for i, r in enumerate(RES_FIT)})
    rows, prior = [], None
    for fc in reversed(FC_GRID):
        # (below the measured band only the product of g and the weights shows)
        below = prior is not None and prior[0] < np.log(np.tan(np.pi * 2.5 * BANDS[0] / FS))
        p = prior = fit(responses[fc], shape, prior, below)
        f0 = np.arctan(np.exp(p[0])) * FS / np.pi
        for res in reversed(RES_FIT):
            err = [np.sqrt(np.mean([error_db(shape.response(p, r, m), h) ** 2 for r, mode, h in responses[fc]
                                    if (r, mode) == (res, m)])) for m in MODES]
            i = shape.at(res, 1)
            rows.append([voices, fc, res, f0, p[1], p[2], *p[i:i + 9], *err])
    return rows[::-1]


def steady_levels(chip):
    """The output's step per step of the volume, silent, by mode and routing."""
    def level(case):
        text = subprocess.run([chip.exe, "dc", chip.model, str(case & 7), str(case >> 3), "1024", "8"],
                              check=True, capture_output=True, text=True).stdout.split()
        volume, out = np.arange(5, 16, 5), np.array(text[6:], float) - float(text[5])
        return volume @ out / (volume @ volume)
    with ThreadPoolExecutor(chip.jobs) as pool:
        levels = list(pool.map(level, range(128)))
    with open(f"tools/ref/filter_dc_{chip.model}.txt", "w", newline="\n") as o:
        o.write("# $18 bits 7-4, $17 bits 2-0, output (16-bit scale) per step of the volume\n")
        for case, v in enumerate(levels):
            o.write(f"{case >> 3} {case & 7} {v:.2f}\n")


def run(build, model, jobs):
    chip = Chip(build, model, jobs)
    steady_levels(chip)
    every = range(16)
    k = []
    for fc, targets in chip.measure(1, RES_FCS[model], every).items():
        p = fit(targets, Shape(dict(enumerate(np.eye(16))), dict.fromkeys(every, 0)))[1:17]
        k.append((p - p[15]) / (p[0] - p[15]))
        print(model, "fc", fc, "s(res)", " ".join(f"{v:.3f}" for v in k[-1]), flush=True)
    s = np.minimum.accumulate(np.mean(k, axis=0))
    with open(f"tools/ref/filter_q_{model}.txt", "w", newline="\n") as o:
        o.write("# res  s: k = kb(fc) + ka(fc) * s (fitted at fc " + ", ".join(map(str, RES_FCS[model])) + ")\n")
        for r in every:
            o.write(f"{r} {s[r]:.4f}\n")
    work = [(model, v, chip.measure(v, FC_GRID, RES_FIT), s) for v in VOICES[model]]
    with ProcessPoolExecutor(len(work)) as pool:
        rows = [r for part in pool.map(fit_voices, work) for r in part]
    with open(f"tools/ref/filter_fit_{model}.txt", "w", newline="\n") as o:
        o.write("# voices fc res  f0 Hz  ka kb   LP: wl wb wh   BP: wl wb wh   HP: wl wb wh   rms dB of LP BP HP\n")
        for r in rows:
            text = (f"{r[0]} {r[1]} {r[2]} {r[3]:.1f} " + " ".join(f"{v:.4f}" for v in r[4:15])
                    + "   " + " ".join(f"{v:.2f}" for v in r[15:]))
            o.write(text + "\n")
            print(model, text, flush=True)


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--build", default="build/ref")
    ap.add_argument("--jobs", type=int, default=12)
    ap.add_argument("models", nargs="*", default=["6581", "8580"])
    a = ap.parse_args()
    for m in a.models:
        run(a.build, m, a.jobs)
