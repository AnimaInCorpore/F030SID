; F030SID filter coefficient test harness: the coefficient words for every
; third fc and every res, both chip models, the routing and the mode running
; through all their values, to COEFOUT.BIN (big-endian longs a1 a2 a3 k4 wl wb wh).
; tools/player/coef_gate.py compares them with the C routine's.

        include "xbios.i"
        include "sidtab.i"

        global  start

FC_STEP         equ     3

        text
start:
        lea     outbuf,a1
        moveq   #0,d6                   ; routing in bits 0-2, mode in bits 3-5
        lea     tab6581,a0
        bsr.s   sweep
        lea     tab8580,a0
        bsr.s   sweep
        move.l  a1,d7
        sub.l   #outbuf,d7
        Fcreate out_name,#0
        tst.l   d0
        bmi.s   exit
        move.w  d0,out_handle
        Fwrite  out_handle,d7,outbuf
        Fclose  out_handle
exit:   Pterm0

sweep:  moveq   #0,d0
.fc:    moveq   #0,d1
.res:   add.l   #29,d6
        and.l   #127,d6
        move.l  d1,d5
        lsl.l   #4,d1
        move.l  d6,d2
        and.l   #7,d2
        or.l    d2,d1                   ; the $17 byte
        move.l  d6,d2
        lsr.l   #3,d2
        bsr     filter_coeffs
        lea     32(a1),a1
        move.l  d5,d1
        addq.l  #1,d1
        cmp.l   #16,d1
        bne.s   .res
        addq.l  #FC_STEP,d0
        cmp.l   #2048,d0
        bcs.s   .fc
        rts

        include "filtcoef.s"

        data
out_name:       dc.b    'COEFOUT.BIN',0
        even
tab6581:        incbin  "sidtab_6581.bin"
tab8580:        incbin  "sidtab_8580.bin"

        bss
out_handle:     ds.w    1
outbuf:         ds.l    2*683*16*8
        end
