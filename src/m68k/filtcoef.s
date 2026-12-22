; F030SID player: the filter coefficient words
;
; The 68030 side of the DSP's state-variable filter: sid_filter_coeffs() of
; src/ref/sid_ref.c in 68030 arithmetic, word for word (tools/player/
; coef_gate.py compares the two over the fc/res range). Table lookups, five
; 64-bit products and a reciprocal by table with linear interpolation: no divide.
;
;   k  = kb + ka*s(res)           D  = 1 + g*g + g*k
;   a1 = 1/D       a2 = g*a1      a3 = g*g*a1      k4 = k/4
;                                 (Q21 until the Q23 words are formed)
;   dc = the mixer's steady level, by mode and routing
; and the weights of the filter's three outputs, summed over the selected modes
; and interpolated between two of the resonances 0, 8 and 15.

FSET_ROWS       equ     2048*4          ; a set: g by fc, then the rows by fc/16: ka, kb,
FROW_SIZE       equ     29*4            ; and at resonance 0, 8 and 15 three weights per mode
FROW_NODE       equ     9*4

; d0 = fc (0..2047), d1 = the $17 byte (resonance, routing), d2 = the mode (bit 0 LP,
; 1 BP, 2 HP, 3 voice 3 off), a0 = sidtab_<model>, a1 -> eight longs: a1, a2, a3, k4, dc,
; wl, wb, wh
filter_coeffs:
        movem.l d0-d7/a2-a5,-(sp)
        and.l   #$7ff,d0
        moveq   #7,d3
        and.l   d1,d3
        move.b  filt_routed(pc,d3.l),d3 ; the set for this many routed voices
        move.l  a0,a2
        add.l   #SIDTAB_FSET,a2
        move.l  (a2,d3.l*4),a3
        add.l   a0,a3
        move.l  d0,d3
        lsr.l   #4,d3
        mulu.w  #FROW_SIZE,d3
        lea     FSET_ROWS(a3),a4
        add.l   d3,a4                   ; the row: ka, kb, the weights

        moveq   #7,d3                   ; dc, by mode and routing
        and.l   d1,d3
        moveq   #$f,d4
        and.l   d2,d4
        lsl.l   #3,d4
        or.l    d4,d3
        move.l  a0,a2
        add.l   #SIDTAB_DC,a2
        move.l  (a2,d3.l*4),16(a1)

        lsr.l   #4,d1
        and.l   #$f,d1                  ; resonance
        lea     8(a4),a2
        cmp.w   #8,d1
        bcs.s   .low
        lea     FROW_NODE(a2),a2        ; from resonance 8 on
.low:   moveq   #0,d3                   ; the selected modes' weights together, here
        moveq   #0,d4
        moveq   #0,d5
        sub.l   a5,a5                   ; and the way to the next resonance's
        moveq   #0,d6
        moveq   #0,d7
        lsr.l   #1,d2
        bcc.s   .nolp
        bsr.w   .add
.nolp:  lea     12(a2),a2
        lsr.l   #1,d2
        bcc.s   .nobp
        bsr.w   .add
.nobp:  lea     12(a2),a2
        lsr.l   #1,d2
        bcc.s   .nohp
        bsr.w   .add
.nohp:  move.l  a0,a2
        add.l   #SIDTAB_T,a2
        move.l  (a2,d1.l*4),d2          ; t, Q15
        exg     d0,a5                   ; w = w0 + ((((w1 - w0) >> 9) * t) >> 6)
        sub.l   d3,d0
        sub.l   d4,d6
        sub.l   d5,d7
        asr.l   #8,d0
        asr.l   #8,d6
        asr.l   #8,d7
        asr.l   #1,d0
        asr.l   #1,d6
        asr.l   #1,d7
        muls.l  d2,d0
        muls.l  d2,d6
        muls.l  d2,d7
        asr.l   #6,d0
        asr.l   #6,d6
        asr.l   #6,d7
        add.l   d0,d3
        add.l   d6,d4
        add.l   d7,d5
        exg     d0,a5
        movem.l d3-d5,20(a1)

        move.l  a0,a2
        add.l   #SIDTAB_S,a2
        move.l  (a2,d1.l*4),d7          ; s
        move.l  (a4)+,d2
        bsr.w   .mulq21
        add.l   (a4),d2
        move.l  d2,12(a1)               ; k4 = kb + ((ka * s) >> 21)
        move.l  (a3,d0.l*4),d7          ; g
        bsr.w   .mulq21
        move.l  d2,d1                   ; gk = (g * k) >> 21
        move.l  d7,d2
        bsr.w   .mulq21
        move.l  d2,d5                   ; g2 = (g * g) >> 21
        move.l  d7,d0                   ; g
        add.l   d1,d2
        add.l   #1<<21,d2               ; d = 1 + g2 + gk
        moveq   #0,d6                   ; e: d = m * 2^e, m in [1, 2)
.norm:  cmp.l   #2<<21,d2
        bcs.s   .m
        lsr.l   #1,d2
        addq.l  #1,d6
        bra.s   .norm
.m:     sub.l   #1<<21,d2
        move.l  d2,d3
        and.l   #$1fff,d3               ; fraction, 13 bits
        moveq   #13,d4
        lsr.l   d4,d2                   ; index, 8 bits
        move.l  a0,a2
        add.l   #SIDTAB_RECIP,a2
        move.l  (a2,d2.l*4),d7          ; 1/m: the table, interpolated
        move.l  d7,d1
        sub.l   4(a2,d2.l*4),d1
        mulu.l  d3,d1
        lsr.l   d4,d1
        sub.l   d1,d7
        lsr.l   d6,d7                   ; a1, Q24
        move.l  d0,d2
        bsr.s   .mula1
        move.l  d2,4(a1)                ; a2 = (g * a1) >> 22
        move.l  d5,d2
        bsr.s   .mula1
        move.l  d2,8(a1)                ; a3 = (g2 * a1) >> 22
        lsr.l   #1,d7
        cmp.l   #$7fffff,d7
        bls.s   .a1
        move.l  #$7fffff,d7
.a1:    move.l  d7,(a1)
        movem.l (sp)+,d0-d7/a2-a5
        rts

.add:   add.l   (a2),d3                 ; a mode's three weights, at both resonances
        add.l   4(a2),d4
        add.l   8(a2),d5
        add.l   FROW_NODE(a2),a5
        add.l   FROW_NODE+4(a2),d6
        add.l   FROW_NODE+8(a2),d7
        rts

.mulq21:                                ; d2 = (d2 * d7) >> 21
        mulu.l  d7,d3:d2
        moveq   #21,d4
        lsr.l   d4,d2
        moveq   #11,d4
        lsl.l   d4,d3
        or.l    d3,d2
        rts

.mula1:                                 ; d2 = min((d2 * d7) >> 22, $7fffff)
        mulu.l  d7,d3:d2
        moveq   #22,d4
        lsr.l   d4,d2
        moveq   #10,d4
        lsl.l   d4,d3
        or.l    d3,d2
        cmp.l   #$7fffff,d2
        bls.s   .ok
        move.l  #$7fffff,d2
.ok:    rts

filt_routed:                            ; by the routing bits: the number of voices less one
        dc.b    0,0,0,1,0,1,1,2
        even
