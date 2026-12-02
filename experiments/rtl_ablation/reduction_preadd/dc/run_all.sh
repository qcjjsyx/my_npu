#!/usr/bin/env bash
set -euo pipefail

root=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)
library_name=scc28nhkcp_hsc35p140_rvt_tt_v0p9_25c_basic.db
default_lib_dir=/backup/pdk/SMIC/SMIC28HKC/SC/HSC35P140/SCC28NHKCP_HSC35P140_RVT_V0p2/liberty/0.9v
export SMIC_LIB=${SMIC_LIB:-"$default_lib_dir/$library_name"}
export SYNOPSYS_SYN_LIB=${SYNOPSYS_SYN_LIB:-/mnt/edatools/synopsys/syn/V-2023.12-SP3/libraries/syn}
dc=${DC_SHELL:-dc_shell}

for command in "$dc" sha256sum python3; do
    command -v "$command" >/dev/null || { printf 'Missing command: %s\n' "$command" >&2; exit 1; }
done
dc=$(command -v "$dc")
case "$dc" in
    /*) ;;
    *) dc="$PWD/$dc" ;;
esac

if [[ ${SMIC_LIB##*/} != "$library_name" || ! -r $SMIC_LIB ]]; then
    printf 'SMIC_LIB must point to a readable %s (current path: %s)\n' "$library_name" "$SMIC_LIB" >&2
    exit 1
fi
SMIC_LIB=$(cd -- "$(dirname -- "$SMIC_LIB")" && pwd -P)/$library_name
SYNOPSYS_SYN_LIB=$(cd -- "$SYNOPSYS_SYN_LIB" && pwd -P)
libraries=("$SMIC_LIB")
for lib in dft_jtag dw_foundation dft_lbist standard dft_mbist; do
    [[ -r $SYNOPSYS_SYN_LIB/$lib.sldb ]] || { printf 'Missing %s.sldb in %s\n' "$lib" "$SYNOPSYS_SYN_LIB" >&2; exit 1; }
    libraries+=("$SYNOPSYS_SYN_LIB/$lib.sldb")
done

(cd -- "$root" && sha256sum -c bundle.sha256 >/dev/null)
mkdir -p -- "$root/runs"
run=$(mktemp -d "$root/runs/$(date +%Y%m%d_%H%M%S).XXXXXX")
export REDUCTION_DC_ROOT=$root
sha256sum -- "${libraries[@]}" > "$run/libraries.sha256"
printf 'Run directory: %s\n' "$run"

failed=0
for point in 0p800ns 2p000ns; do
    for variant in A B; do
        result="$run/$point/$variant"
        mkdir -p "$result"/{work,db,output,rpts,log}
        printf 'Running %s %s\n' "$point" "$variant"
        if ! (cd -- "$result/work" && REDUCTION_DC_POINT=$point REDUCTION_DC_VARIANT=$variant \
            "$dc" -f "$root/dc/run_dc.tcl" </dev/null > ../log/dc.log 2>&1); then
            printf 'DC exited with an error; see %s/log/dc.log\n' "$result" >&2
            failed=1
        fi
        awk '/^[[:space:]]*Version V-/ {print; exit}' "$result/log/dc.log" > "$result/log/dc_version.txt"
        if [[ ! -s $result/log/dc_version.txt ]] ||
           ! awk '/^INFO: DC ablation complete / {done=1} /^[[:space:]]*Error:/ {err=1}
                END {exit (!done || err)}' "$result/log/dc.log" ||
           [[ ! -s $result/log/analyze.log ]] ||
           ! awk '/^[[:space:]]*Error:/ {err=1} END {exit err}' "$result/log/analyze.log"; then
            printf 'Incomplete or error in DC/analyze logs at %s/log\n' "$result" >&2
            failed=1
        fi
    done
done

python3 "$root/summarize.py" "$run" || failed=1
printf 'Return reports and logs from: %s\n' "$run"
exit "$failed"
