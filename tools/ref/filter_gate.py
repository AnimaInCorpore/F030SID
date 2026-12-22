#!/usr/bin/env python3
"""Gate the reference filter/mixer against reSID by spectrum and polarity.

The filter is not bit-exact (reSID integrates an analog model at 985 kHz, the
reference a TPT filter at 49 kHz); the gate is the response error. The same
voice is routed through the filter in each mode / cutoff / resonance, reSID's
chip output is taken per cycle and resampled to the codec rate, and the Welch
spectra are compared in sixth-octave bands, 100 Hz - 12 kHz, wherever reSID's
response is within 40 dB of its peak and 10 dB above what it puts out with no
filter output selected (its dither and finite-gain summers). The 6581's cutoff falls with the number of
voices routed, so it is also graded with all three.

The voice plays saw and pulse notes, a new pitch every 16 ms. --noise plays
noise instead. The 6581's cutoff also depends on what goes through the filter,
by an octave at worst (fc 700, high resonance), and one linear filter can only
be right for one of the two; the parameters are fitted to notes.

What is compared is the filter path's response: each band's power divided by the
spectrum of the same voice routed past the filter. That takes the stimulus out:
the model's edges are band-limited with a short kernel and its noise aliases,
which is the oscillators' business, not the filter's. The unfiltered path's own
level error is printed first ("direct").

Magnitudes cannot show an inverted output, which cancels against the voices
routed past the filter where the chip adds them, and the reverse. So each case
also takes the complex response of both (the cross-spectrum with the voice
routed past the filter) and correlates the two: +1 is the same phase at every
frequency, -1 an inverted output. Every case must be above LIMIT_PHASE.

Usage: filter_gate.py [--build build/ref] [--quick] [--noise]
"""
import argparse, os, subprocess, sys
import numpy as np
from concurrent.futures import ThreadPoolExecutor
from scipy.signal import csd, resample, welch

ROOT = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".."))
CLOCK = 985248.0
FS = 25175000.0 / 512
NOISE_FREQ = (0x4000, 0x3d00, 0x3a00)        # LFSR shifted at ~15 kHz: little energy above the codec Nyquist
CYCLES = 2_000_000
EDGES = 100 * 2 ** (np.arange(6 * np.log2(120) + 1) / 6)       # sixth octaves, 100 Hz - 12 kHz
RANGE_DB = 40.0              # graded: this far below reSID's peak response,
FLOOR_DB = 10.0              # and this far above its own floor
LIMIT_LP_DB = 10.0           # no low-pass case worse than this (the common mode in music)
LIMIT_MEAN_DB = 6.0          # mean rms error over all cases
LIMIT_PHASE = 0.0            # every case: the response correlates with reSID's (an inverted output is negative)


def run(cmd):
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode:
        sys.exit(f"failed: {' '.join(cmd)}\n{r.stderr}")


def notes(voices):
    """Saw and pulse notes of random pitch (60 Hz - 1 kHz) and width; the voices take turns."""
    rng = np.random.default_rng(1)
    for i, cycle in enumerate(range(0, CYCLES - 100, 5250)):
        v = i % voices
        pitch, width = int(1021 * (1000 / 60) ** rng.random()), int(0x400 + 0x800 * rng.random())
        for k, (reg, value) in enumerate(((0, pitch & 255), (1, pitch >> 8), (3, width >> 8), (4, 0x21 if rng.random() < 0.5 else 0x41))):
            yield cycle + 60 + 21 * k, 7 * v + reg, value


def trace_for(path, fc, res, routed, mode, voices, noise):
    filt = (1 << voices) - 1 if routed else 0
    with open(path, "w") as t:
        for reg, v in ((21, fc & 7), (22, fc >> 3), (23, (res << 4) | filt), (24, (mode << 4) | 15)):
            t.write(f"0 {reg} {v}\n")
        for i in range(voices):
            for reg, v in ((0, NOISE_FREQ[i] & 255), (1, NOISE_FREQ[i] >> 8), (5, 0), (6, 0xf0), (4, 0x81 if noise else 0x21)):
                t.write(f"0 {7 * i + reg} {v}\n")
        if not noise:
            for at, reg, v in notes(voices):
                t.write(f"{at} {reg} {v}\n")
        t.write(f"end {CYCLES}\n")


def spectra(build, model, trace, out):
    resid = os.path.join(ROOT, "third_party", "resid")
    run([os.path.join(build, "oracle_resid"), "mix", model, trace, out + ".i32"])
    run([os.path.join(build, "ref_run"), model, trace, resid, out + ".ex", out + ".bl"])
    chip = np.fromfile(out + ".i32", dtype=np.int32).astype(np.float64)
    ref = np.loadtxt(out + ".bl", dtype=np.int64, usecols=(5,)).astype(np.float64)
    n = len(ref)
    chip = resample(chip - chip[len(chip) // 2:].mean(), n)
    skip = n // 5
    chip, ref = chip[skip:] - chip[skip:].mean(), ref[skip:] - ref[skip:].mean()
    f, pc = welch(chip, FS, nperseg=8192)
    f, pr = welch(ref, FS, nperseg=8192)
    return bands(f, pc), bands(f, pr), chip, ref


def bands(f, spectrum):
    return np.array([spectrum[(f >= a) & (f < b)].sum() for a, b in zip(EDGES, EDGES[1:])])


def phase_match(direct, chip, ref, sel):
    """Correlation of the two complex responses against the unfiltered voice, -1..1."""
    h = [bands(*csd(dry, wet, FS, nperseg=8192))[sel] / power[sel]
         for dry, wet, power in ((direct[2], chip, direct[0]), (direct[3], ref, direct[1]))]
    return np.vdot(h[0], h[1]).real / np.sqrt(np.vdot(h[0], h[0]).real * np.vdot(h[1], h[1]).real)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--build", default="build/ref")
    ap.add_argument("--quick", action="store_true")
    ap.add_argument("--noise", action="store_true", help="noise instead of notes")
    ap.add_argument("--jobs", type=int, default=8)
    args = ap.parse_args()
    out = os.path.join(args.build, "filt")
    os.makedirs(out, exist_ok=True)
    cases = []
    for model in ("6581", "8580"):
        for mode, name in ((1, "LP"), (2, "BP"), (4, "HP"), (5, "notch")):
            for fc in (60, 300, 700, 1000, 1300, 1600, 1900):
                for res in (0, 8, 15):
                    cases.append((model, name, mode, fc, res, 1))
                if model == "6581":
                    cases.append((model, name, mode, fc, 8, 3))
    if args.quick:
        cases = [c for c in cases if c[3] == 1300 and c[4] in (0, 15)]
    print(f"{'chip':<6}{'mode':<7}{'voices':>6}{'fc':>6}{'res':>5}{'mean dB':>9}{'rms dB':>8}{'worst dB':>9}{'phase':>7}")
    rows = []
    direct = {}
    tones = [(m, name, 0, 1000, 0, v) for m, v in (("6581", 1), ("6581", 3), ("8580", 1)) for name in ("direct", "floor")]

    def measure(case):
        model, name, mode, fc, res, voices = case
        base = os.path.join(out, f"g_{model}_{name}_{fc}_{res}_{voices}")
        trace_for(base + ".trace", fc, res, name != "direct", mode, voices, args.noise)
        got = spectra(args.build, model, base + ".trace", base)
        for ext in (".trace", ".i32", ".ex", ".bl"):
            os.remove(base + ext)
        return got

    pool = ThreadPoolExecutor(args.jobs)
    floor = {}
    for (model, name, _, _, _, voices), got in zip(tones, pool.map(measure, tones)):
        if name == "floor":
            floor[model, voices] = got[0]
            continue
        direct[model, voices] = got
        d = 10 * np.log10(got[1] / got[0])
        print(f"{model:<6}{name:<7}{voices:>6}{'':>6}{'':>5}{d.mean():>9.2f}{np.sqrt((d ** 2).mean()):>8.2f}{np.abs(d).max():>9.2f}")
    for (model, name, mode, fc, res, voices), (pc, pr, chip, ref) in zip(cases, pool.map(measure, cases)):
        dry = direct[model, voices]
        hc, hr = 10 * np.log10(pc / dry[0]), 10 * np.log10(pr / dry[1])
        sel = (hc > hc.max() - RANGE_DB) & (pc > floor[model, voices] * 10 ** (FLOOR_DB / 10))
        d = hr[sel] - hc[sel]
        mean, rms, worst = d.mean(), np.sqrt((d ** 2).mean()), np.abs(d).max()
        phase = phase_match(dry, chip, ref, sel)
        print(f"{model:<6}{name:<7}{voices:>6}{fc:>6}{res:>5}{mean:>9.2f}{rms:>8.2f}{worst:>9.2f}{phase:>7.2f}")
        rows.append((model, name, rms, phase))
    print()
    for model in ("6581", "8580"):
        means = [(n, [x[2] for x in rows if x[:2] == (model, n)]) for n in ("LP", "BP", "HP", "notch")]
        print(f"{model:<6} mean rms " + ", ".join(f"{n} {np.mean(r):.2f}" for n, r in means if r) + " dB")
    for name in ("LP", "BP", "HP", "notch"):
        r = [x[2] for x in rows if x[1] == name]
        if r:
            print(f"{name:<6} mean rms {np.mean(r):.2f} dB, worst {np.max(r):.2f} dB, "
                  f"phase match worst {min(x[3] for x in rows if x[1] == name):+.2f}")
    mean_all = np.mean([x[2] for x in rows])
    lp_worst = max([x[2] for x in rows if x[1] == "LP"] or [0.0])
    phase_worst = min(x[3] for x in rows)
    ok = mean_all < LIMIT_MEAN_DB and lp_worst < LIMIT_LP_DB and phase_worst > LIMIT_PHASE
    print(f"all    mean rms {mean_all:.2f} dB (limit {LIMIT_MEAN_DB}), worst LP {lp_worst:.2f} dB (limit {LIMIT_LP_DB}), "
          f"worst phase match {phase_worst:+.2f} (limit {LIMIT_PHASE}): " + ("PASS" if ok else "FAIL"))
    return 0 if ok else 1

if __name__ == "__main__":
    sys.exit(main())
