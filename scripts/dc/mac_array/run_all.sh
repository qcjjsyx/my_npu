#!/usr/bin/env bash
set -euo pipefail

root=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd -P)
commands="$root/dc"
library_name=scc28nhkcp_hsc35p140_rvt_tt_v0p9_25c_basic.db
default_lib_dir=/backup/pdk/SMIC/SMIC28HKC/SC/HSC35P140/SCC28NHKCP_HSC35P140_RVT_V0p2/liberty/0.9v
export SMIC_LIB=${SMIC_LIB:-"$default_lib_dir/$library_name"}
export SYNOPSYS_SYN_LIB=${SYNOPSYS_SYN_LIB:-/mnt/edatools/synopsys/syn/V-2023.12-SP3/libraries/syn}
dc=${DC_SHELL:-dc_shell}

die() { printf '%s\n' "$*" >&2; exit 1; }
read -r -a targets <<< "${TARGETS:-blocks 4x4 8x8}"
read -r -a points <<< "${POINTS:-0p800ns 2p000ns}"
(("${#targets[@]}" && "${#points[@]}")) || die "Select at least one target and point"
need_blocks=0
for target in "${targets[@]}"; do
    case "$target" in
        blocks|4x4|8x8) need_blocks=1 ;;
        4x4-flat) ;;
        *) die "Unknown TARGETS entry: $target" ;;
    esac
done
for point in "${points[@]}"; do
    case "$point" in
        0p800ns|2p000ns) ;;
        *) die "Unknown POINTS entry: $point" ;;
    esac
done

for program in "$dc" sha256sum python3; do
    command -v "$program" >/dev/null || die "Missing command: $program"
done
dc=$(command -v "$dc")
[[ $dc = /* ]] || dc="$PWD/$dc"

[[ ${SMIC_LIB##*/} = "$library_name" && -r $SMIC_LIB ]] ||
    die "SMIC_LIB must point to a readable $library_name (current path: $SMIC_LIB)"
SMIC_LIB=$(cd -- "$(dirname -- "$SMIC_LIB")" && pwd -P)/$library_name
SYNOPSYS_SYN_LIB=$(cd -- "$SYNOPSYS_SYN_LIB" && pwd -P)
libraries=("$SMIC_LIB")
for lib in dft_jtag dw_foundation dft_lbist standard dft_mbist; do
    [[ -r "$SYNOPSYS_SYN_LIB/$lib.sldb" ]] || die "Missing dependency: $SYNOPSYS_SYN_LIB/$lib.sldb"
    libraries+=("$SYNOPSYS_SYN_LIB/$lib.sldb")
done

(cd -- "$root" && sha256sum -c bundle.sha256 >/dev/null)
mkdir -p -- "$root/runs"
run=$(mktemp -d "$root/runs/$(date +%Y%m%d_%H%M%S).XXXXXX")
cp -- "$root/bundle.sha256" "$run/bundle.sha256"
sha256sum -- "${libraries[@]}" > "$run/libraries.sha256"
if [[ -n ${LIBRARY_MANIFEST:-} ]]; then
    cmp -s "$LIBRARY_MANIFEST" "$run/libraries.sha256" ||
        die "Configured library paths or SHA-256 hashes differ from $LIBRARY_MANIFEST"
fi
export MAC_ARRAY_DC_ROOT=$root
printf 'Run directory: %s\n' "$run"

run_dc() {
    local point=$1 tag=$2 script=$3
    local result="$run/$1/$2" status=0
    mkdir -p -- "$result"/{work,db,output,rpts,log}
    printf 'Running %s %s\n' "$point" "$tag"
    (
        cd -- "$result/work" || exit 1
        export MAC_ARRAY_DC_POINT=$point MAC_ARRAY_DC_TARGET=$tag
        sha256sum -c "$run/libraries.sha256" > ../log/libraries.check || exit 1
        "$dc" -f "$commands/$script" </dev/null > ../log/dc.log 2>&1
    ) || status=$?
    if [[ -e "$result/log/dc.log" ]]; then
        awk '/^[[:space:]]*Version V-/ {print; exit}' "$result/log/dc.log" > "$result/log/dc_version.txt"
    fi
    if ((status)) || [[ ! -s "$result/log/dc_version.txt" || ! -s "$result/log/analyze.log" ||
                       ! -s "$result/output/$tag.mapped.ddc" ]] ||
       ! awk -v marker="INFO: DC mac_array complete $point $tag" \
           '$0 == marker {done=1} /^[[:space:]]*Error:/ {err=1} END {exit (!done || err)}' "$result/log/dc.log" ||
       ! awk '/^[[:space:]]*Error:/ {err=1} END {exit err}' "$result"/rpts/*.rpt "$result/log/analyze.log"; then
        printf 'DC failed or reports are incomplete: %s\n' "$result" >&2
        return 1
    fi
}

failed=0
for point in "${points[@]}"; do
    export MAC_ARRAY_DC_BLOCKS="$run/$point"
    blocks_ok=1
    if ((need_blocks)); then
        for block in mac_input_convert mac_core; do
            run_dc "$point" "$block" run_dc_block.tcl || { blocks_ok=0; failed=1; }
        done
    fi
    for target in "${targets[@]}"; do
        case "$target" in
            blocks) continue ;;
            4x4-flat)
                export MAC_ARRAY_DC_ROWS=4 MAC_ARRAY_DC_COLS=4 MAC_ARRAY_DC_FLOW=flat
                tag=array_4x4_flat
                ;;
            *)
                if ((!blocks_ok)); then
                    printf 'Skipping %s %s because prerequisite blocks failed\n' "$point" "$target" >&2
                    continue
                fi
                export MAC_ARRAY_DC_ROWS=${target%x*} MAC_ARRAY_DC_COLS=${target#*x} MAC_ARRAY_DC_FLOW=hier
                tag=array_$target
                ;;
        esac
        [[ ! -d "$run/$point/$tag" ]] || continue
        run_dc "$point" "$tag" run_dc_array.tcl || failed=1
    done
done

if ((!failed)); then
    python3 "$commands/summarize.py" "$run" > "$run/summary.json" || failed=1
fi
printf 'Return reports and logs from: %s\n' "$run"
exit "$failed"
