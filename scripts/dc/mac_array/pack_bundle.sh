#!/usr/bin/env bash
set -euo pipefail

source_dir=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)
repo=$(cd -- "$source_dir/../../.." && pwd -P)
out=${1:-"$repo/results/synthesis/dc/mac_array/bundle"}
mkdir -p -- "$out"
out=$(cd -- "$out" && pwd -P)
bundle=$(mktemp -d "$out/mac_array.XXXXXX")

paths=()
for list in mac_array.f new_arch_mac.f new_arch_convert.f; do
    file="hardware/filelists/$list"
    paths+=("$file")
    if [[ $list = mac_array.f ]]; then
        while IFS= read -r rtl; do
            [[ -n $rtl ]] && paths+=("$rtl")
        done < "$repo/$file"
    fi
done
for path in "${paths[@]}"; do
    mkdir -p -- "$bundle/$(dirname -- "$path")"
    cp -- "$repo/$path" "$bundle/$path"
done
printf '%s\n' hardware/rtl/verilog/mac_array/mac_array.v > "$bundle/hardware/filelists/mac_array_top.f"

mkdir -- "$bundle/dc"
for name in dc_common.tcl run_dc_block.tcl run_dc_array.tcl top_0p800ns.sdc top_2p000ns.sdc \
            disable.sdc run_all.sh pack_bundle.sh summarize.py; do
    cp -p -- "$source_dir/$name" "$bundle/dc/$name"
done
(
    cd -- "$bundle"
    find hardware dc -type f -print | LC_ALL=C sort | while IFS= read -r path; do
        sha256sum -- "$path"
    done > bundle.sha256
    sha256sum -c bundle.sha256 >/dev/null
)
tar -C "$out" -czf "$bundle.tar.gz" "${bundle##*/}"
printf 'Bundle directory: %s\nArchive: %s.tar.gz\n' "$bundle" "$bundle"
