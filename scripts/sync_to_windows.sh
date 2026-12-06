#!/usr/bin/env bash
# Copy the shell (and later our plugin + rtl) to the Windows build folder.
# Windows side: subst X: C:\Users\andyk\Desktop\MY_DOCUMENTS\ECE509\vivado_build
# Never touches build/ on the Windows side (Vivado output lives there).
set -euo pipefail
SRC=$(cd "$(dirname "$0")/.." && pwd)
DST=/mnt/c/Users/andyk/Desktop/MY_DOCUMENTS/ECE509/vivado_build

# no --delete here: Vivado writes logs/.Xil into script/ while building
rsync -rt --exclude .git --exclude build/ \
    "$SRC/open-nic/open-nic-shell/" "$DST/open-nic-shell/"
# Plugin + RTL keep their relative layout: plugin/l4_lb/build_box_322mhz.tcl
# reads ../../rtl, i.e. X:\rtl
mkdir -p "$DST/plugin/l4_lb" "$DST/rtl" "$DST/scripts"
rsync -rt --delete "$SRC/plugin/l4_lb/" "$DST/plugin/l4_lb/"
rsync -rt --delete "$SRC/rtl/" "$DST/rtl/"
rsync -rt "$SRC/scripts/"*.tcl "$DST/scripts/"
echo "synced -> $DST (X:\\open-nic-shell, X:\\plugin\\l4_lb, X:\\rtl)"
