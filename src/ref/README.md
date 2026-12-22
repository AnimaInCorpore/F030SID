# SID voice reference model

`sid_ref.c` is the executable specification of the DSP voice kernel: the three
SID voices (oscillator, noise, waveform tables, DAC, envelope, hard sync, ring
modulation, test bit) rendered one 49,169.921875 Hz codec frame at a time in
the integer arithmetic of the DSP56001. It is gated against reSID
(`third_party/resid`) on register traces. The filter, external filter and
mixer are included too. Their response is graded against reSID by spectrum;
the DSP must match this C model exactly, including the mixer output.

```sh
git submodule update --init third_party/resid
make ref-gate        # builds the oracle and the reference, runs both gates
```

`make` needs a host C/C++ compiler (`HOST_CC`, `HOST_CXX`), `perl` (reSID's
table converter) and `python3` with numpy and scipy. On Windows run it from an
MSYS2 shell with the UCRT64 toolchain on `PATH`. Last results:
`tools/ref/gate_results.txt`.

## What the gates establish

1. **Exact.** For 11 traces on both chip models (8 random traces of all
   registers on all voices, an ADSR-bug trace, a noise trace, a sync/ring
   trace; 22 runs, about 670k frames) the reference's per-frame voice output,
   24-bit phase, 23-bit noise LFSR, envelope counter and rate counter are
   identical to reSID clocked with `SID::clock(n)` once per frame. This covers
   every waveform and combination, the combined-waveform tables of both
   models, the 6581 accumulator clearing, noise write-back, test-bit LFSR
   reset, hard sync and ring modulation across the three voices, the ADSR
   delay bug, and gate edges within a frame. A deliberate one-cycle error in
   the envelope step is caught immediately, so the gate is sensitive.

2. **Band-limited.** For steady saw, pulse and triangle notes at 110, 441,
   1013, 2008 and 3801 Hz, reSID is clocked one SID cycle at a time and the
   chip output is ideally low-passed and read at the uniform codec instants.
   The model's `bl` output has 4-point polyBLEP on saw/pulse edges and the
   waveform evaluated at the true sample instant. In-band alias power
   relative to the note, in dB (full table in `../../tools/ref/gate_results.txt`):

   | | naive (reSID fast mode) | bl, 8580 | bl, 6581 |
   | --- | ---: | ---: | ---: |
   | saw 441 Hz | -21.8 | -58.3 | -48.8 |
   | saw 3801 Hz | -10.8 | -47.7 | -36.6 |
   | pulse 441 Hz | -20.0 | -55.0 | -55.0 |
   | pulse 3801 Hz | -9.5 | -52.5 | -52.5 |
   | triangle 441 Hz | -58.6 (8580) | -61.3 | -46.7 |

   Level against the band-limited chip is within 1 dB (the kernel is a mild
   low-pass: -0.05 dB at 441 Hz, up to -1 dB for a narrow pulse at 3.8 kHz).

   The kernel (`blep_table.h`, designed by `tools/ref/gen_blep_table.py`) is a
   table, so its shape costs the DSP nothing. Up to v0.2 it was the cubic
   B-spline, whose treble loss was the largest error of an unfiltered tune:

   | against the chip's output, dB | 8 kHz | 10 kHz | 12 kHz | 14 kHz | 16 kHz |
   | --- | ---: | ---: | ---: | ---: | ---: |
   | B-spline (v0.2) | -1.0 | -1.8 | -2.8 | -4.3 | -6.3 |
   | current kernel | 0.0 | -0.3 | -0.9 | -1.9 | -3.4 |

   The current one also aliases 2-3 dB less, except for a narrow pulse at the
   very top of the range (3.8 kHz: -52.5 dB, was -57.4). Four points do not
   allow much more of both: `WEIGHT` in the generator trades one for the other.

Findings from building the gate, relevant to the DSP design:

- **The sample-instant correction matters.** The codec grid is 20.0376 SID
  cycles per frame, so the integer-cycle sample instants jitter by up to one
  cycle. Evaluating the phase at the true instant (`ph = acc + freq * eps`,
  one multiply per voice) is worth 5-18 dB: without it saw/pulse polyBLEP
  reaches only about -39 to -49 dB.
- **The 6581 DAC limits saw and triangle.** Its R-2R ladder (2R/R = 2.2) is
  not linear: the ramp has kinks at every multiple of 0x100 codes, 129 DAC
  units at 0x800 (3% of the 4064-unit span), 67 at 0x400/0xC00, 35 and 19
  elsewhere. They are real chip behaviour and real discontinuities that an
  edge-only polyBLEP leaves alone, costing 7-9 dB against the 8580. Putting
  polyBLEP on the biggest three kinks should remove roughly 7 dB of that
  (an estimate from the kink sizes, not measured) for three more edge
  evaluations per saw voice; not done.
- Triangle gains little from the instant correction (its error is the DAC
  kinks plus the slope discontinuity, which a polyBLAMP would address).

## Filter, mixer and external filter

`sid_ref_write` takes registers 21..24 for `$15..$18`. `sid_frame_t.mix_bl` is the
chip output (16-bit scale) per codec frame, fed with the band-limited voices (what
the DSP renders; `mix` is the same fed with the naive voices):

- routing (`$17` low nibble), voice 3 off, mode bits LP/BP/HP, volume `$18`;
- a TPT state-variable filter (Zavalishin) with 48-bit states: `g = tan(pi f0 / fs)`
  and `k = kb(fc) + ka(fc) * s(res)` from `filter_tables.h` (the 68030 derives the
  words `a1 a2 a3 k/4` on a register write). Each output of the chip is a mix of
  the model's three (lp, bp, hp); the selected outputs' weights are summed on the
  host, so the DSP multiplies by three weights whatever the mode. The low-pass and
  high-pass weights are negative, as on the chip: both outputs are inverted against
  the voices routed past the filter, the band-pass output is not;
- the mixer's steady level (`dc`, by mode and routing): the voices do not swing
  around zero and the 6581's summers add their own. The external filter takes it
  out, so it is heard only when the volume, the routing or the mode moves it;
- the external filters, a 15.9 kHz low-pass and a 15.9 Hz high-pass, one-pole TPT;
- the mixer scale per model, calibrated on reSID (`mix_cal`, `oracle_resid cal`).

The filter's parameters are measured from reSID, not derived.
`tools/ref/filter_fit.py` plays saw and pulse notes at changing pitches through
reSID's filter for 37 cutoffs, the resonances 0, 8 and 15 and each output, divides
the response by that of the same voices routed past the filter, and fits f0, the
damping and the nine weights per cutoff to magnitude and phase, 70 Hz - 18 kHz (the
resonance's curve `s` from all 16 settings at three cutoffs). What it takes into
account:

- **A mix of the model's outputs** makes up for the bilinear transform, whose
  low-pass and band-pass fall to zero at half the codec rate, and for the 6581's
  outputs, which are not clean: its band-pass holds a share of low-pass, its
  high-pass a share of band-pass.
- **The weights depend on the resonance**, between those three settings along `s`:
  a resonant 6581 filter distorts, which fills the band far above a low cutoff, and
  one without resonance does not.
- **The 6581's cutoff falls with what goes through it**, so it has a set of
  parameters each for one, two and three routed voices, fitted to two levels
  (sustain 15 and 8) at once. The 8580 is linear and has one set.

`tools/ref/gen_filter_tables.py` turns `filter_fit_<model>.txt`,
`filter_q_<model>.txt` and `filter_dc_<model>.txt` into `filter_tables.h`.

`make filter-gate` (`tools/ref/filter_gate.py`) routes the same notes (bit-exact in
both, but for the band-limited edges) through each mode, seven cutoffs and three
resonances, the 6581 also with three voices, and compares the filter path's
response (the output's spectrum over that of the voices routed past the filter, so
the stimulus and its aliasing cancel) of reSID and the reference in sixth-octave
bands over 100 Hz - 12 kHz. Results (`tools/ref/filter_gate_results.txt`), mean rms
error per mode in dB; "before" is the previous filter, fitted to a noise voice at
one level with one gain per output, on the same test:

| | low-pass | band-pass | high-pass | notch |
| --- | ---: | ---: | ---: | ---: |
| 6581, before | 5.8 | 8.7 | 4.1 | 4.0 |
| 6581 | 1.8 | 1.9 | 1.3 | 2.3 |
| 8580, before | 0.6 | 0.3 | 1.6 | 1.2 |
| 8580 | 0.2 | 0.2 | 0.4 | 0.2 |

The stimulus matters on the 6581. `filter_gate.py --noise` plays noise instead,
which moves the cutoff differently: around fc 700 at high resonance by an octave. No
linear filter can be right for both; the parameters are fitted to notes. With noise
the 6581's means are 2.5, 2.1, 2.3 and 2.3 dB (before: 2.1, 6.8, 2.2 and 3.5).

A magnitude cannot show an inverted output, so the gate also correlates the two
complex responses against the unfiltered voices (+1: the same phase throughout,
-1: inverted) and fails if any case is negative; the worst is +0.70. Up to v0.2
the low-pass and high-pass outputs had the wrong sign, so filtered voices cancelled
against unfiltered ones where the chip adds them, and the reverse.

Steps of the volume register, which is how a SID plays samples and where the click
of a volume change comes from, were nearly missing up to v0.2, because the model
left out the steady level. Volume switched between 0 and 15, against reSID:

| | 6581 | 8580 |
| --- | ---: | ---: |
| before, no voice / all voices routed to the low-pass | -46 / -48 dB | -29 / -29 dB |
| now | +0.3 / +1.0 dB | +0.4 / +0.3 dB |

Known gaps: the 6581 below fc 700, where one filter for all levels is 2-6 dB off
(the worst case of the gate is the low-pass at fc 300, resonance 15: 6.6 dB): its
cutoff follows the signal, within a note as well, and the DSP's coefficients are the
host's, which does not know the level. A filter fitted to one level alone would
reach 1-3 dB there. The distortion products themselves are not modelled; the weights
give their bands the right level at most. The steps of the volume
are equal in the model; on the 6581 the lower ones are 10% larger and the upper
ones 15% smaller.

## Model scope

Follows reSID's **bulk** clocking (`clock(delta_t)`): one call per frame
advances every unit by that frame's whole cycle count (20 or 21; a 24-bit
accumulator add decides). reSID's single-cycle path has pipeline delays
(2-cycle gate-to-state delay, 2-cycle noise shift delay) that a frame model
cannot reproduce; this model matches the bulk path, which is what the oracle
runs. The rule for register writes: a write is applied at the start of the
frame containing its cycle, up to 20 cycles (about 20 us) early.

Not modelled: the 6581's nonlinear filter distortion, the external-input pin; the OSC3/ENV3/POT readbacks; the 8580 triangle-saw read
pipeline; bus value decay; the single-cycle pipelines above; noise and
combined waveforms in `bl` (they pass through at the integer cycle).

## 24-bit audit

All state fits a 24-bit word (phase 24, freq 16, pw 12, LFSR 23, rate
counter 15, envelope 8; the voice product is under 2^21). Where a 24-bit word
is not enough, the DSP's 56-bit accumulator or the host takes over:

| Quantity | Width | On the DSP |
| --- | --- | --- |
| `freq * eps` (phase extrapolation) | 40 bits | one MPY, accumulator |
| polyBLEP position `d * 4 / D` (distance to the edge over the phase step per frame) | 48 / 24 bits | `DIV` near an edge: 16 quotient bits on the general path, 24 on the fast pulse path |
| `D` = freq * cycles per frame | 21 bits | one MPY on a frequency write |
| polyBLEP correction `jump * t` and the final `wave * env` | 33-37 bits | MPY/MAC into the accumulator, one rounding to 24 |
| cycles per frame, Q24 | 29 bits | only its fraction (24 bits) is added per frame; the integer part is a constant 20 |
| DAC and combined-wave tables | 12 bit data | host-generated; combined tables are reSID's data files |

The tables (wave DAC, envelope DAC, the 16 combined waveforms) are built at start
by `sid_tables_init` in host tools; the polyBLEP and filter tables are generated
headers. Player builds embed them
using `gen_player_tables.c`; the Falcon loads and uploads those embedded tables. reSID's `wave*.dat` and code are GPL-licensed, and this
directory is derived from them.

## Files

- `sid_ref.h`, `sid_ref.c`: the model.
- `blep_table.h`, `filter_tables.h`: generated by `../../tools/ref/gen_blep_table.py`
  and `gen_filter_tables.py`.
- `../../tools/ref/oracle_resid.cc`: reSID driven frame-by-frame (`frames`) or
  cycle-by-cycle (`cycles`); built against `third_party/resid`.
- `../../tools/ref/ref_run.c`: runs the model on a trace.
- `../../tools/ref/voice_gate.py`: both gates.
- `../../tools/ref/make_voice_traces.py`: regenerates `tests/traces/voice_*.trace`.

The final chip output follows the DSP's tie-to-even rounding. Bit-exact output
and real-time playback are separate checks; the latest player timing results
are in [the two-minute load check](../../docs/performance.md#two-minute-load-check).
