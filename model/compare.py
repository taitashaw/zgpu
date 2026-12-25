#!/usr/bin/env python3
"""Compare zgpu run outputs (.fb framebuffers and .json counters).

Usage:
  compare.py <prefixA> <prefixB>
      Compares every <prefixA>_<n>.fb / .json with <prefixB>_<n>.fb / .json.
      Prints per-run pixel mismatch counts, the first 10 mismatching pixels
      with both values, and counter differences ("cycles" is ignored).
  compare.py --dir <dirA> <dirB> [--quiet]
      Finds every scene prefix in dirA and dirB (files named <scene>_<n>.fb)
      and prints one summary line per scene, then a total line.
      --quiet prints only failing scenes and the total.

Exit code 0 only if everything matches (same set of runs, all pixels, all
counters). A missing file, a malformed .fb, or an empty run set is a failure.
"""

import json
import os
import re
import sys

W = 320
NPIX = 320 * 240                    # 76,800
COUNTERS = ("tris_drawn", "tris_culled", "tris_rejected", "pix_tested", "pix_written")
_HEX4 = re.compile(r"^[0-9a-f]{4}$")


def read_fb(path):
    """Return (list of 76,800 ints, error string or None)."""
    try:
        with open(path, "r") as f:
            lines = f.read().split("\n")
    except OSError as e:
        return None, "cannot read %s: %s" % (path, e)
    if lines and lines[-1] == "":
        lines.pop()
    if len(lines) != NPIX:
        return None, "%s: %d lines, expected %d" % (path, len(lines), NPIX)
    vals = []
    for i, s in enumerate(lines):
        if not _HEX4.match(s):
            return None, "%s: line %d is %r, expected 4 lowercase hex digits" % (path, i + 1, s)
        vals.append(int(s, 16))
    return vals, None


def read_json(path):
    try:
        with open(path, "r") as f:
            d = json.load(f)
    except (OSError, ValueError) as e:
        return None, "cannot read %s: %s" % (path, e)
    missing = [k for k in COUNTERS if k not in d]
    if missing:
        return None, "%s: missing keys %s" % (path, ", ".join(missing))
    return d, None


def runs_of(prefix):
    """Run numbers n for which <prefix>_<n>.fb or .json exists."""
    d = os.path.dirname(prefix) or "."
    base = os.path.basename(prefix)
    pat = re.compile("^" + re.escape(base) + r"_(\d+)\.(fb|json)$")
    out = set()
    try:
        names = os.listdir(d)
    except OSError:
        return []
    for name in names:
        m = pat.match(name)
        if m:
            out.add(int(m.group(1)))
    return sorted(out)


def compare_run(pa, pb, n, verbose=True, max_list=10):
    """Compare run n. Returns (pixel_mismatches, counter_diffs, errors)."""
    lines = []
    errs = 0
    fa, ea = read_fb("%s_%d.fb" % (pa, n))
    fb, eb = read_fb("%s_%d.fb" % (pb, n))
    mism = 0
    if ea or eb:
        for e in (ea, eb):
            if e:
                lines.append("  ERROR " + e)
                errs += 1
    else:
        bad = [i for i in range(NPIX) if fa[i] != fb[i]]
        mism = len(bad)
        lines.append("run %d: %d of %d pixels differ" % (n, mism, NPIX))
        for i in bad[:max_list]:
            lines.append("  pixel (%3d,%3d) index %5d: A=%04x B=%04x" % (i % W, i // W, i, fa[i], fb[i]))
    ja, ea = read_json("%s_%d.json" % (pa, n))
    jb, eb = read_json("%s_%d.json" % (pb, n))
    cdiff = 0
    if ea or eb:
        for e in (ea, eb):
            if e:
                lines.append("  ERROR " + e)
                errs += 1
    else:
        for k in COUNTERS:
            if ja[k] != jb[k]:
                cdiff += 1
                lines.append("  counter %s: A=%s B=%s" % (k, ja[k], jb[k]))
        if cdiff == 0:
            lines.append("  counters match: " + " ".join("%s=%s" % (k, ja[k]) for k in COUNTERS))
    if verbose:
        print("\n".join(lines))
    return mism, cdiff, errs


def compare_prefixes(pa, pb, verbose=True):
    """Returns (ok, summary dict)."""
    ra, rb = runs_of(pa), runs_of(pb)
    summ = {"runs": len(ra), "pix": 0, "cnt": 0, "err": 0, "missing": []}
    if not ra and not rb:
        if verbose:
            print("ERROR no runs found for %s or %s" % (pa, pb))
        summ["err"] += 1
        return False, summ
    onlya = sorted(set(ra) - set(rb))
    onlyb = sorted(set(rb) - set(ra))
    if onlya or onlyb:
        summ["missing"] = ["A only: %s" % onlya] if onlya else []
        summ["missing"] += ["B only: %s" % onlyb] if onlyb else []
        summ["err"] += len(onlya) + len(onlyb)
        if verbose:
            print("ERROR run sets differ: A has %s, B has %s" % (ra, rb))
    for n in sorted(set(ra) & set(rb)):
        p, c, e = compare_run(pa, pb, n, verbose=verbose)
        summ["pix"] += p
        summ["cnt"] += c
        summ["err"] += e
    ok = summ["pix"] == 0 and summ["cnt"] == 0 and summ["err"] == 0
    return ok, summ


def scenes_in(d):
    pat = re.compile(r"^(.*)_(\d+)\.(fb|json)$")
    out = set()
    for name in os.listdir(d):
        m = pat.match(name)
        if m:
            out.add(m.group(1))
    return out


def compare_dirs(da, db, quiet=False):
    sa, sb = scenes_in(da), scenes_in(db)
    names = sorted(sa | sb)
    npass = nfail = 0
    for s in names:
        if s not in sa or s not in sb:
            nfail += 1
            print("FAIL %-28s missing in %s" % (s, "A" if s not in sa else "B"))
            continue
        ok, summ = compare_prefixes(os.path.join(da, s), os.path.join(db, s), verbose=False)
        if ok:
            npass += 1
            if not quiet:
                print("PASS %-28s runs=%d" % (s, summ["runs"]))
        else:
            nfail += 1
            extra = (" " + "; ".join(summ["missing"])) if summ["missing"] else ""
            print("FAIL %-28s runs=%d pixel_mismatches=%d counter_diffs=%d errors=%d%s"
                  % (s, summ["runs"], summ["pix"], summ["cnt"], summ["err"], extra))
    print("TOTAL %d scenes: %d pass, %d fail" % (len(names), npass, nfail))
    return nfail == 0 and len(names) > 0


def main(argv):
    if len(argv) >= 3 and argv[0] == "--dir":
        quiet = "--quiet" in argv[3:]
        return 0 if compare_dirs(argv[1], argv[2], quiet=quiet) else 1
    if len(argv) != 2:
        print(__doc__)
        return 2
    ok, summ = compare_prefixes(argv[0], argv[1], verbose=True)
    print("%s: %d runs, %d pixel mismatches, %d counter differences, %d errors"
          % ("MATCH" if ok else "MISMATCH", summ["runs"], summ["pix"], summ["cnt"], summ["err"]))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
