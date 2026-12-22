// reSID oracle for the F030SID reference model.
//
//   oracle_resid frames <6581|8580> <trace> <out.tsv>
//       Clocks reSID's SID::clock(n) once per codec frame with exactly the
//       frame lengths and write timing src/ref/sid_ref.c uses, and dumps the
//       per-voice state the reference must reproduce bit for bit.
//
//   oracle_resid cycles <6581|8580> <trace> <voice 0-2> <out.i32>
//       Clocks reSID one SID cycle at a time (its cycle-exact path, with
//       writes at their exact cycle) and dumps Voice::output() after every
//       cycle as int32. This is the band-limiting ground truth.
//
// Trace format: "cycle reg value" per line (decimal or 0x hex), a final
// "end cycle" line. Registers 0..20 are the three voices' 7 registers each.
//
// reSID keeps its voices private; the hack below is for this test tool only.

#include <cmath>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <string>
#include <vector>

#define private public
#define protected public
#include "sid.h"
#undef private
#undef protected

#include "sid_ref.h"

struct Write { long long cycle; unsigned reg, value; };

static bool read_trace(const char *path, std::vector<Write> &w, long long &end)
{
    FILE *f = fopen(path, "r");
    char line[256];
    end = 0;
    if (!f) { perror(path); return false; }
    while (fgets(line, sizeof line, f)) {
        char *p = line;
        while (*p == ' ' || *p == '\t') ++p;
        if (*p == '#' || *p == '\n' || *p == 0) continue;
        if (!strncmp(p, "end", 3)) { end = strtoll(p + 3, nullptr, 0); continue; }
        Write x;
        if (sscanf(p, "%lli %i %i", &x.cycle, (int *)&x.reg, (int *)&x.value) == 3)
            w.push_back(x);
    }
    fclose(f);
    return end > 0;
}

static void setup(reSID::SID &sid, bool is8580)
{
    sid.set_chip_model(is8580 ? reSID::MOS8580 : reSID::MOS6581);
    // Any non-FAST method: FAST fakes a one-cycle write pipeline on the 8580.
    sid.set_sampling_parameters(985248.0, reSID::SAMPLE_RESAMPLE, 44100.0);
    sid.reset();
}

int main(int argc, char **argv)
{
    if (argc < 4) {
        fprintf(stderr, "usage: %s frames|cycles 6581|8580 trace [voice] out\n", argv[0]);
        return 2;
    }
    const std::string mode = argv[1];
    const bool is8580 = !strcmp(argv[2], "8580");
    std::vector<Write> writes;
    long long end = 0;

    static reSID::SID sid;              // (zeroed: reset() leaves some state as it finds it)
    setup(sid, is8580);
    // oracle_resid cal <6581|8580> <routed 0|1> <fc> <res> <mode> [wave]
    // Steady voice 1 note (wave: 0x10 tri, 0x20 saw, 0x40 pulse), at full
    // sustain and volume 15; prints the rms and mean of the chip output over
    // the final 400k cycles: the gain staging of mixer and filter.
    if (mode == "cal" && argc >= 7) {
        const unsigned routed = atoi(argv[3]), fc = atoi(argv[4]), res = atoi(argv[5]), fm = atoi(argv[6]);
        const unsigned wave = argc >= 8 ? strtoul(argv[7], 0, 0) : 0x20;
        sid.write(0x15, fc & 7);
        sid.write(0x16, fc >> 3);
        sid.write(0x17, (res << 4) | routed);
        sid.write(0x18, (fm << 4) | 15);
        sid.write(0, 0x00); sid.write(1, 0x10);          // 0x1000 = ~240 Hz
        sid.write(2, 0x00); sid.write(3, 0x08);
        sid.write(5, 0x00); sid.write(6, 0xf0);
        sid.write(4, wave | 1);
        double sum = 0, sq = 0; long long cnt = 0;
        for (long long c = 0; c < 1000000; c++) {
            sid.clock(1);
            if (c >= 600000) { double o = sid.output(); sum += o; sq += o * o; cnt++; }
        }
        double mean = sum / cnt;
        printf("%s routed=%u fc=%u res=%u mode=%u mean=%.1f rms=%.1f\n", argv[2], routed, fc, res, fm, mean, sqrt(sq / cnt - mean * mean));
        return 0;
    }

    // oracle_resid dc <6581|8580> <filt> <mode> <fc> <res>
    // The silent chip's level ahead of the external filter (which removes its
    // steady part), at volume 0, 5, 10 and 15.
    if (mode == "dc" && argc >= 7) {
        const unsigned filt = atoi(argv[3]), fm = atoi(argv[4]), fc = atoi(argv[5]), res = atoi(argv[6]);
        const auto put = [&](unsigned reg, unsigned value) { sid.write(reg, value); sid.clock(); };
        sid.enable_external_filter(false);
        put(21, fc & 7); put(22, fc >> 3); put(23, (res << 4) | filt);
        printf("%s %u %u %u %u", argv[2], filt, fm, fc, res);
        for (unsigned volume = 0; volume <= 15; volume += 5) {
            put(24, (fm << 4) | volume);
            double sum = 0;
            for (long c = 0; c < 200000; c++) {
                sid.clock();
                if (c >= 100000) sum += sid.output();
            }
            printf(" %.1f", sum / 100000);
        }
        printf("\n");
        return 0;
    }
    // oracle_resid filter <6581|8580> <fc> <res> <filt> <mode> <voices> <sustain> <cycles> <out.f32>
    // The first <voices> voices play at <sustain>, routed by <filt>: saw and pulse
    // notes of random pitch (60 Hz - 1 kHz) and width, a new one every 16 ms. The
    // chip output, band-limited (windowed sinc, 48 frames) and read at the codec
    // rate, as floats: what tools/ref/filter_fit.py measures the filter with.
    if (mode == "filter" && argc >= 11) {
        const unsigned fc = atoi(argv[3]), res = atoi(argv[4]), filt = atoi(argv[5]), fm = atoi(argv[6]);
        const int voices = atoi(argv[7]), sustain = atoi(argv[8]);
        const long cycles = atol(argv[9]);
        const double step = (double)SID_CLOCK_HZ * SID_CODEC_DEN / SID_CODEC_NUM, pi = 3.14159265358979323846;
        const int half = 24, fine = 2048;       // frames to either side, table points per frame
        std::vector<float> taps((size_t)(half + 1) * fine + 2), chip((size_t)cycles), out;
        for (size_t i = 0; i < taps.size(); i++) {
            const double x = (double)i / fine, w = x < half ? 0.5 + 0.5 * cos(pi * x / half) : 0.0;
            taps[i] = (float)((i ? sin(pi * 0.9 * x) / (pi * x) : 0.9) * w / step);
        }
        const auto put = [&](unsigned reg, unsigned value) { sid.write(reg, value); sid.clock(); };
        put(21, fc & 7); put(22, fc >> 3); put(23, (res << 4) | filt); put(24, (fm << 4) | 15);
        for (int v = 0; v < voices; v++) {
            put(7 * v + 5, 0); put(7 * v + 6, sustain << 4);
        }
        uint32_t seed = 1;
        const auto random = [&]() { seed = seed * 1664525 + 1013904223; return (seed >> 8) / 16777216.0; };
        unsigned pitch = 0, width = 0, wave = 0;
        const auto note = [&](int v, long k) {          // a new note takes four cycles, a write in each
            if (k == 0) {
                pitch = (unsigned)(1021 * pow(1000.0 / 60, random()));
                width = 0x400 + (unsigned)(random() * 0x800);
                wave = random() < 0.5 ? 0x21 : 0x41;
                sid.write(7 * v, pitch & 255);
            }
            if (k == 1) sid.write(7 * v + 1, pitch >> 8);
            if (k == 2) sid.write(7 * v + 3, width >> 8);
            if (k == 3) sid.write(7 * v + 4, wave);
        };
        const long every = 5250;                        // the voices take turns
        for (long c = -80000; c < cycles; c++) {
            const long at = (c + 80000) % (3 * every);
            const int v = (int)(at / every);
            if (c >= -60000 && v < voices) note(v, at % every);
            sid.clock();
            if (c >= 0) chip[(size_t)c] = sid.output();
        }
        for (long i = half; i * step + half * step + 1 < cycles; i++) {
            const double at = i * step;
            double sum = 0;
            for (long k = (long)ceil(at - half * step); k <= (long)floor(at + half * step); k++) {
                const float x = (float)(fabs(k - at) / step * fine);
                const int j = (int)x;
                sum += (taps[j] + (taps[j + 1] - taps[j]) * (x - j)) * chip[(size_t)k];
            }
            out.push_back((float)sum);
        }
        FILE *f = fopen(argv[10], "wb");
        if (!f) { perror(argv[10]); return 1; }
        fwrite(out.data(), sizeof(float), out.size(), f);
        fclose(f);
        return 0;
    }

    // oracle_resid response <6581|8580> <fc> <res> <mode> <out.f32>
    // Drives white noise into the external input, routed through the filter
    // (mode: 1 LP, 2 BP, 4 HP bits of $D418 high nibble), volume 15, and dumps
    // input and output decimated by 16 SID cycles (box average) as float pairs.
    if (mode == "response" && argc >= 7) {
        const unsigned fc = atoi(argv[3]), res = atoi(argv[4]), fm = atoi(argv[5]);
        const long long n = 1 << 21;
        sid.set_voice_mask(0x0f);   // let the external input through
        sid.write(0x15, fc & 7);
        sid.write(0x16, fc >> 3);
        sid.write(0x17, (res << 4) | 8);
        sid.write(0x18, (fm << 4) | 15);
        srand(1);
        std::vector<float> buf;
        double si = 0, so = 0;
        for (long long c = 0; c < n; c++) {
            short in = (short)((rand() & 0x1fff) - 0x1000);
            sid.input(in);
            sid.clock(1);
            si += in; so += sid.output();
            if ((c & 15) == 15) { buf.push_back((float)(si / 16)); buf.push_back((float)(so / 16)); si = so = 0; }
        }
        FILE *out = fopen(argv[6], "wb");
        if (!out) { perror(argv[6]); return 1; }
        fwrite(buf.data(), sizeof(float), buf.size(), out);
        fclose(out);
        return 0;
    }

    if (!read_trace(argv[3], writes, end)) return 1;
    size_t wi = 0;

    if (mode == "frames") {
        FILE *out = fopen(argv[4], "w");
        if (!out) { perror(argv[4]); return 1; }
        long long c = 0;
        uint32_t eps = 0;
        for (long long k = 1; c < end; k++) {
            uint32_t peek = eps;
            int n = sid_frame_step(&peek);
            while (wi < writes.size() && writes[wi].cycle < c + n) {
                sid.write(writes[wi].reg, writes[wi].value);
                ++wi;
            }
            n = sid_frame_step(&eps);
            sid.clock(n);
            c += n;
            fprintf(out, "%lld %d", k, n);
            for (int i = 0; i < 3; i++) {
                reSID::Voice &v = sid.voice[i];
                fprintf(out, " %d %u %u %u %u", v.output(),
                        (unsigned)v.wave.accumulator, (unsigned)v.wave.shift_register,
                        (unsigned)v.envelope.envelope_counter,
                        (unsigned)v.envelope.rate_counter);
            }
            fputc('\n', out);
        }
        fclose(out);
        return 0;
    }

    // oracle_resid mix <6581|8580> <trace> <out.i32>: SID::output() (mixer, filter,
    // external filter) after every cycle; registers 21..24 are $15..$18.
    if (mode == "mix" && argc >= 5) {
        FILE *out = fopen(argv[4], "wb");
        if (!out) { perror(argv[4]); return 1; }
        std::vector<int32_t> buf;
        buf.reserve((size_t)end);
        for (long long c = 0; c < end; c++) {
            while (wi < writes.size() && writes[wi].cycle <= c) {
                sid.write(writes[wi].reg, writes[wi].value);
                ++wi;
            }
            sid.clock(1);
            buf.push_back(sid.output());
        }
        fwrite(buf.data(), sizeof(int32_t), buf.size(), out);
        fclose(out);
        return 0;
    }

    if (mode == "cycles" && argc >= 6) {
        const int voice = atoi(argv[4]);
        FILE *out = fopen(argv[5], "wb");
        if (!out || voice < 0 || voice > 2) { perror(argv[5]); return 1; }
        std::vector<int32_t> buf;
        buf.reserve((size_t)end);
        for (long long c = 0; c < end; c++) {
            while (wi < writes.size() && writes[wi].cycle <= c) {
                sid.write(writes[wi].reg, writes[wi].value);
                ++wi;
            }
            sid.clock(1);
            buf.push_back(sid.voice[voice].output());
        }
        fwrite(buf.data(), sizeof(int32_t), buf.size(), out);
        fclose(out);
        return 0;
    }

    fprintf(stderr, "bad mode\n");
    return 2;
}
