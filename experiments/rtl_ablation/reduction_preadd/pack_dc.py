"""Create the relocatable DC A/B bundle from the simulation filelists."""

import argparse
from hashlib import sha256
from pathlib import Path
from shutil import copyfile


HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
RESULTS = ROOT / "results/rtl_ablation/reduction_preadd"
ARCHIVES = {
    "0p800ns": ("03_freq_sweep", "dc/rpts/0p800ns"),
    "2p000ns": ("02_opt_rtl", "dc/rpts"),
}
REPLACED = {"mac_align.v", "mac_reduce.v"}
CORE_REPORTS = ("qor", "area", "delay_max", "clock_gating", "power")


def filelist(path):
    return [ROOT / line for line in path.read_text().splitlines() if line]


def names(paths):
    return [path.name for path in paths]


def digest(path):
    return sha256(path.read_bytes()).hexdigest()


def write_fingerprints(path, sources, relative_to):
    path.write_text("".join(f"{digest(source)}  {source.relative_to(relative_to).as_posix()}\n"
                            for source in sources))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=RESULTS / "dc_bundle")
    output = parser.parse_args().output.resolve()

    a_files = filelist(ROOT / "hardware/filelists/new_arch_mac.f")
    b_files = filelist(HERE / "mac_b.f")
    rtl_names = names(a_files)
    if rtl_names != names(b_files) or len(set(rtl_names)) != len(rtl_names):
        raise ValueError("A and B must read the same ordered, unique module filenames")
    replaced = {a.name for a, b in zip(a_files, b_files, strict=True) if a != b}
    changed = {a.name for a, b in zip(a_files, b_files, strict=True) if digest(a) != digest(b)}
    if replaced != REPLACED or changed != REPLACED:
        raise ValueError(f"Expected only {sorted(REPLACED)} replacements and content changes")

    archived_files = {}
    for point, (archive_name, _) in ARCHIVES.items():
        archive = ROOT / "results/synthesis/dc" / archive_name
        archived_order = (archive / "dc/input/read_rtl_list.tcl").read_text().splitlines()
        if rtl_names != [line.strip() for line in archived_order if line.strip()]:
            raise ValueError(f"Frozen A file order differs from {archive_name}")
        paths = [archive / "rtl" / name for name in rtl_names]
        if [digest(path) for path in paths] != [digest(path) for path in a_files]:
            raise ValueError(f"Frozen A RTL content differs from {archive_name}")
        archived_files[point] = paths

    output.mkdir(parents=True)
    for variant, sources in (("A", a_files), ("B", b_files)):
        rtl = output / "rtl" / variant
        rtl.mkdir(parents=True)
        for source in sources:
            copyfile(source, rtl / source.name)
        write_fingerprints(output / f"rtl_{variant}.sha256", [rtl / name for name in rtl_names], rtl)
    (output / "rtl_files.f").write_text("\n".join(rtl_names) + "\n")

    (output / "dc").mkdir()
    for name in ("run_dc.tcl", "disable.sdc", "top_0p800ns.sdc", "top_2p000ns.sdc"):
        copyfile(HERE / "dc" / name, output / "dc" / name)
    for name in ("run_all.sh", "summarize.py"):
        copyfile(HERE / "dc" / name, output / name)
    (output / "run_all.sh").chmod(0o755)

    for point, (archive_name, reports) in ARCHIVES.items():
        archive_rpts = ROOT / "results/synthesis/dc" / archive_name / reports
        dest = output / "archive" / point / "rpts"
        dest.mkdir(parents=True)
        for kind in CORE_REPORTS:
            name = f"mac_core_{kind}.rpt"
            copyfile(archive_rpts / name, dest / name)
        paths = archived_files[point]
        write_fingerprints(dest.parent / "rtl.sha256", paths, paths[0].parent)

    write_fingerprints(output / "bundle.sha256", sorted(path for path in output.rglob("*") if path.is_file()), output)
    print(output)


if __name__ == "__main__":
    main()
