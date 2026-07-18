#!/usr/bin/env python3
"""
farm_patches.py  --  optional exe patches for the "Farm area (exe patch)" mod
                     for Workers & Resources: Soviet Republic.

Applies two small, reversible byte patches to your local SOVIET64.exe so the
mod's Pyrois script can read each field's exact area and real fertility.
Without them the mod still runs but reports 0 for both.

[area]      Building.fMineQualityOfSource = field area x100
            One 4-byte operand swap in the script-VM struct-fill:
                mov ecx,[rcx+0xDF8]  ->  mov ecx,[rcx+0xE30]
            Side effect: fMineQualityOfSource reads [bld+0xE30] for ALL
            building types, so a script reading a real MINE's quality gets
            the wrong value while patched.

[fertility] Building.fCurrentProduction = field fertility fraction
            Detour + .text code cave: when the VM fills fCurrentProduction
            (reads 0 for FIELDs anyway), the cave calls the game's own
            GetFieldFertility(field, useFertilizer=1) for FIELD buildings
            (type [[bld+0x318]+0x360]==8) and stores the returned fraction
            (1.0 = 100%, capped 2.0 = 200%). Non-field buildings keep their
            genuine fCurrentProduction.

Everything is located by unique byte signature and byte-verified; a command
refuses (per patch) if a signature isn't found exactly once, so on a game
build it doesn't recognise it changes NOTHING and tells you. Fully
reversible: `restore` puts the original bytes back, and Steam -> Verify
integrity of game files always resets the exe to factory state.

Usage: copy this file into the game folder (next to SOVIET64.exe), then with
the game CLOSED:
  python farm_patches.py status
  python farm_patches.py apply    [area|fert]     (default: both)
  python farm_patches.py restore  [area|fert]     (default: both)
"""

import os, sys, struct

HERE = os.path.dirname(os.path.abspath(__file__))

# this script expects to sit in the game folder, next to the exe
EXE = os.path.join(HERE, 'SOVIET64.exe')

IMGBASE = 0x140000000

# === [area] signatures =======================================================
# mov ecx,[rcx+0xDF8] ; mov [rax],ecx   (fMineQualityOfSource <- mine quality)
AREA_VANILLA  = bytes.fromhex('8B89' 'F80D0000' '8908')
# mov ecx,[rcx+0xE30] ; mov [rax],ecx   (fMineQualityOfSource <- area*100)
AREA_PATCHED  = bytes.fromhex('8B89' '300E0000' '8908')
AREA_DISP_OFF = 2
AREA_OLD_DISP = 0x0DF8
AREA_NEW_DISP = 0x0E30

# === [fertility] signatures ==================================================
# vanilla fill of fCurrentProduction (the detour site), 16 bytes:
#   mov rcx,[rsp+0x98] ; mov ecx,[rcx+0xDDC] ; mov [rax],ecx
DETOUR_SIG = bytes.fromhex('48 8B 8C 24 98 00 00 00 8B 89 DC 0D 00 00 89 08'.replace(' ', ''))
DETOUR_LEN = len(DETOUR_SIG)          # 16 -> return target = detour_va + 16
RETURN_OFF = DETOUR_LEN

# GetFieldFertility prologue (unique):
#   mov rax,rsp ; mov [rax+8],rcx ; sub rsp,0xA8
FERT_FN_SIG = bytes.fromhex('48 8B C4 48 89 48 08 48 81 EC A8 00 00 00'.replace(' ', ''))

# code-cave template (71 bytes); two rel32 filled in at apply time
CAVE_HEAD = bytes.fromhex((
    '48 8B 94 24 98 00 00 00'   # mov rdx,[rsp+0x98]      ; building
    '50'                        # push rax                ; save dest slot
    '48 8B 82 18 03 00 00'      # mov rax,[rdx+0x318]     ; type sub-struct
    '48 85 C0'                  # test rax,rax
    '74 20'                     # je  ZERO
    '83 B8 60 03 00 00 08'      # cmp dword[rax+0x360],8  ; FIELD?
    '75 17'                     # jne ZERO
    '48 83 EC 28'               # sub rsp,0x28            ; shadow + align
    '33 C9'                     # xor ecx,ecx             ; arg1 unused
    '41 B8 01 00 00 00'         # mov r8d,1               ; useFertilizer=1
).replace(' ', ''))             # ends right before the call opcode
CAVE_MID = bytes.fromhex((      # from after the call's rel32 ..
    '48 83 C4 28'               # add rsp,0x28
    'EB 08'                     # jmp STORE
    'F3 0F 10 82 DC 0D 00 00'   # ZERO: movss xmm0,[rdx+0xDDC]  ; original value
    '58'                        # STORE: pop rax
    'F3 0F 11 00'               # movss [rax],xmm0
).replace(' ', ''))             # .. up to before the final jmp opcode
CALL_OFF = 0x2A                 # E8 at this cave offset
JMP_OFF  = 0x42                 # E9 at this cave offset
CAVE_LEN = 0x47                 # 71 bytes total
CAVE_SIG = CAVE_HEAD[:8]        # to recognise our own cave

# === PE helpers ==============================================================

def _pe_sections(data):
    pe = data.index(b'PE\0\0'); coff = pe + 4
    nsec = struct.unpack_from('<H', data, coff + 2)[0]
    optsz = struct.unpack_from('<H', data, coff + 16)[0]
    sect = coff + 20 + optsz
    secs = []
    for i in range(nsec):
        off = sect + i * 40
        nm = data[off:off + 8].rstrip(b'\0').decode('latin1')
        vsz, va, rsz, raw = struct.unpack_from('<IIII', data, off + 8)
        secs.append((nm, va, vsz, raw, rsz))
    return secs

def _text(secs):
    for nm, va, vsz, raw, rsz in secs:
        if nm == '.text':
            return va, vsz, raw, rsz
    raise RuntimeError('.text not found')

def va2off(secs, va):
    r = va - IMGBASE
    for nm, sva, vsz, raw, rsz in secs:
        if sva <= r < sva + rsz:
            return raw + (r - sva)
    return None

def off2va(secs, off):
    for nm, sva, vsz, raw, rsz in secs:
        if raw <= off < raw + rsz:
            return IMGBASE + sva + (off - raw)
    return None

def _find_all_text(data, secs, needle):
    tva, tvsz, traw, trsz = _text(secs)
    hits, pos, end = [], traw, traw + trsz
    while True:
        j = data.find(needle, pos, end)
        if j == -1:
            break
        hits.append(j); pos = j + 1
    return hits

def find_unique(data, sig, what):
    n = data.count(sig)
    if n != 1:
        raise RuntimeError('%s: expected 1 match, found %d -- aborting (wrong/updated build?)' % (what, n))
    return data.index(sig)

def load():
    if not os.path.isfile(EXE):
        sys.exit('SOVIET64.exe not found next to this script -- copy '
                 'farm_patches.py into the game folder first')
    with open(EXE, 'rb') as f:
        return bytearray(f.read())

def save(data):
    try:
        with open(EXE, 'wb') as f:
            f.write(data)
    except PermissionError:
        sys.exit('cannot write SOVIET64.exe -- close the game first')

# === [area] patch ============================================================

def area_state(data, secs):
    """Return ('vanilla'|'patched'|'unknown', file_offset_or_None)."""
    v = _find_all_text(data, secs, AREA_VANILLA)
    p = _find_all_text(data, secs, AREA_PATCHED)
    if len(v) == 1 and len(p) == 0:
        return 'vanilla', v[0]
    if len(p) == 1 and len(v) == 0:
        return 'patched', p[0]
    return 'unknown (vanilla sig x%d, patched sig x%d)' % (len(v), len(p)), None

def area_apply(data, secs):
    st, off = area_state(data, secs)
    if st == 'patched':
        print('[area] already applied'); return False
    if st != 'vanilla':
        print('[area] %s -- NOT patching (wrong/updated build?)' % st); return False
    cur = struct.unpack_from('<I', data, off + AREA_DISP_OFF)[0]
    if cur != AREA_OLD_DISP:
        print('[area] unexpected disp %#x at site -- NOT patching' % cur); return False
    struct.pack_into('<I', data, off + AREA_DISP_OFF, AREA_NEW_DISP)
    print('[area] applied @ 0x%X: fMineQualityOfSource = [field+0xE30] (area x100)'
          % off2va(secs, off))
    return True

def area_restore(data, secs):
    st, off = area_state(data, secs)
    if st == 'vanilla':
        print('[area] already vanilla'); return False
    if st != 'patched':
        print('[area] %s -- NOT restoring' % st); return False
    struct.pack_into('<I', data, off + AREA_DISP_OFF, AREA_OLD_DISP)
    print('[area] restored: fMineQualityOfSource reads mine quality again')
    return True

# === [fertility] patch =======================================================

def _find_own_cave(data):
    """Offsets matching our FULL cave layout (head + call + mid + jmp).
    The 8-byte head alone also occurs in vanilla game code, so matching
    only CAVE_SIG would find false positives."""
    out, i = [], data.find(CAVE_SIG)
    while i != -1:
        if (data[i:i + CALL_OFF] == CAVE_HEAD
                and data[i + CALL_OFF] == 0xE8
                and data[i + CALL_OFF + 5:i + JMP_OFF] == CAVE_MID
                and data[i + JMP_OFF] == 0xE9):
            out.append(i)
        i = data.find(CAVE_SIG, i + 1)
    return out

def fert_state(data):
    """Return 'vanilla' | 'patched' | 'unknown'."""
    if data.count(DETOUR_SIG) == 1:
        return 'vanilla'
    if _find_own_cave(data):
        return 'patched'
    return 'unknown'

def _find_cave(data, secs, need):
    """VA of the largest run of 0x00 in .text that is >= `need` bytes, 16-aligned."""
    tva, tvsz, traw, trsz = _text(secs)
    tb = data[traw:traw + trsz]
    best = None  # (length, start_off)
    i = 0
    while i < len(tb):
        if tb[i] == 0:
            j = i
            while j < len(tb) and tb[j] == 0:
                j += 1
            if (j - i) >= need and (best is None or (j - i) > best[0]):
                best = (j - i, traw + i)
            i = j
        else:
            i += 1
    if best is None:
        raise RuntimeError('no code cave of %d bytes found in .text' % need)
    return (off2va(secs, best[1]) + 15) & ~0xF

def _build_cave(cave_va, fert_fn_va, return_va):
    call_rel = fert_fn_va - (cave_va + CALL_OFF + 5)
    jmp_rel  = return_va  - (cave_va + JMP_OFF + 5)
    cave = (CAVE_HEAD
            + b'\xE8' + struct.pack('<i', call_rel)
            + CAVE_MID
            + b'\xE9' + struct.pack('<i', jmp_rel))
    assert len(cave) == CAVE_LEN, len(cave)
    return cave

def fert_apply(data, secs):
    st = fert_state(data)
    if st == 'patched':
        print('[fertility] already applied'); return False
    if st != 'vanilla':
        print('[fertility] state "%s" -- NOT patching (wrong/updated build?)' % st); return False
    try:
        doff       = find_unique(data, DETOUR_SIG, '[fertility] detour site')
        fert_off   = find_unique(data, FERT_FN_SIG, '[fertility] GetFieldFertility')
    except RuntimeError as e:
        print(e); return False
    detour_va  = off2va(secs, doff)
    return_va  = detour_va + RETURN_OFF
    fert_fn_va = off2va(secs, fert_off)
    cave_va    = _find_cave(data, secs, CAVE_LEN + 0x10)
    cave_off   = va2off(secs, cave_va)
    if any(data[cave_off:cave_off + CAVE_LEN]):
        print('[fertility] chosen cave at 0x%X is not empty -- NOT patching' % cave_va); return False

    data[cave_off:cave_off + CAVE_LEN] = _build_cave(cave_va, fert_fn_va, return_va)
    rel = cave_va - (detour_va + 5)
    data[doff:doff + DETOUR_LEN] = b'\xE9' + struct.pack('<i', rel) + b'\x90' * (DETOUR_LEN - 5)
    print('[fertility] applied: detour @ 0x%X -> cave 0x%X -> call GetFieldFertility 0x%X'
          % (detour_va, cave_va, fert_fn_va))
    return True

def fert_restore(data, secs):
    st = fert_state(data)
    if st == 'vanilla':
        print('[fertility] already vanilla'); return False
    if st != 'patched':
        print('[fertility] state "%s" -- NOT restoring' % st); return False
    # for each full-layout cave match, find the detour that targets it:
    # an E9 whose destination is the cave, followed by 11 NOPs (our shape)
    tva, tvsz, traw, trsz = _text(secs)
    for coff in _find_own_cave(data):
        cave_va = off2va(secs, coff)
        for off in range(traw, traw + trsz - 5):
            if data[off] == 0xE9:
                rel = struct.unpack_from('<i', data, off + 1)[0]
                if ((off2va(secs, off) + 5 + rel) == cave_va
                        and data[off + 5:off + DETOUR_LEN] == b'\x90' * (DETOUR_LEN - 5)):
                    data[off:off + DETOUR_LEN] = DETOUR_SIG
                    data[coff:coff + CAVE_LEN] = b'\x00' * CAVE_LEN
                    print('[fertility] restored to vanilla (cave zeroed)')
                    return True
    print('[fertility] could not locate the installed detour -- NOT restoring')
    return False

# === commands ================================================================

def cmd_status(_):
    data = load(); secs = _pe_sections(data)
    ast, aoff = area_state(data, secs)
    print('exe: %s' % EXE)
    print('[area]      %s%s' % (ast, ('  @ 0x%X' % off2va(secs, aoff)) if aoff is not None else ''))
    print('[fertility] %s' % fert_state(data))

def _run(target, area_fn, fert_fn, verb):
    data = load(); secs = _pe_sections(data)
    changed = False
    if target in ('both', 'area'):
        changed |= area_fn(data, secs)
    if target in ('both', 'fert'):
        changed |= fert_fn(data, secs)
    if changed:
        save(data)
        print('%s written. status now:' % verb)
        cmd_status(None)
    else:
        print('no changes written.')

def cmd_apply(target):
    _run(target, area_apply, fert_apply, 'apply')

def cmd_restore(target):
    _run(target, area_restore, fert_restore, 'restore')

def main():
    cmd    = sys.argv[1] if len(sys.argv) > 1 else 'status'
    target = sys.argv[2] if len(sys.argv) > 2 else 'both'
    if target not in ('both', 'area', 'fert'):
        sys.exit('unknown target %r (use: area | fert)' % target)
    fn = {'status': cmd_status, 'apply': cmd_apply, 'restore': cmd_restore}.get(cmd)
    if fn is None:
        print(__doc__); return 1
    fn(target)
    return 0

if __name__ == '__main__':
    sys.exit(main())
