#!/usr/bin/env python3
"""Generate iCommands.h (C++ enum) from DCS-OpenSource/LuaToolsPlugin iCommands.lua.

The latest iCommands.lua is downloaded from GitHub.

Prerequisites:
    - Python 3.6 or later; only the standard library is used
    - network access to raw.githubusercontent.com

The header is written to flyt-EFM-dcsJSBSim/iCommands.h beside this script.
"""
import os
import re
import sys
import urllib.request

SRC = ("https://raw.githubusercontent.com/DCS-OpenSource/LuaToolsPlugin/"
       "HEAD/iCommands.lua")
DST = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                   "flyt-EFM-dcsJSBSim", "iCommands.h")

assign_re = re.compile(r"^\s*([A-Za-z_]\w*)\s*=\s*(-?\d+)\s*$")
comment_re = re.compile(r"^\s*--\s?(.*)$")

header = """// =============================================================================
//  iCommands.h  -  DCS World input command identifiers
// -----------------------------------------------------------------------------
//  Auto-generated from iCommands.lua.  DO NOT EDIT BY HAND.
//
//  Source: DCS-OpenSource / LuaToolsPlugin
//          https://github.com/DCS-OpenSource/LuaToolsPlugin
//          (file: iCommands.lua)
//
//  These are the numeric command codes DCS passes to ed_fm_set_command().
//  Regenerate with gen_icommands_header.py if the upstream list changes.
// =============================================================================
#pragma once

#include <map>
#include <string>

namespace DCS {

enum iCommand : int {
"""

mid = """};

// Resolve a command name (e.g. "iCommandPlaneFlapsOn") to its numeric code,
// so aceFMconfig.xml can bind inputs by symbolic name.  Returns -1 if unknown.
inline int iCommandFromName(const std::string& name)
{
    static const std::map<std::string, int> byName = {
"""

footer = """    };
    auto it = byName.find(name);
    return it == byName.end() ? -1 : it->second;
}

} // namespace DCS
"""

lines_out = []
seen = {}
try:
    with urllib.request.urlopen(SRC, timeout=30) as response:
        source = response.read().decode("utf-8-sig")
except (OSError, UnicodeError) as exc:
    sys.exit(f"ERROR: cannot fetch {SRC}: {exc}")

for line in source.splitlines():
    m = assign_re.match(line)
    if m:
        name, val = m.group(1), int(m.group(2))
        if name in seen:
            # duplicate name: skip, note as comment
            lines_out.append(f"    // (dup) {name} = {val}  // already defined as {seen[name]}")
            continue
        seen[name] = val
        lines_out.append(f"    {name} = {val},")
        continue
    cm = comment_re.match(line)
    if cm:
        txt = cm.group(1).strip()
        if txt and "diagnostic" not in txt:
            lines_out.append(f"    // {txt}")
        continue
    # blank / other lines -> blank for readability
    if line.strip() == "":
        lines_out.append("")

if not seen:
    sys.exit(f"ERROR: no commands found in {SRC}")

name_lines = [f'        {{"{n}", {v}}},' for n, v in seen.items()]

with open(DST, "w", encoding="utf-8") as f:
    f.write(header)
    f.write("\n".join(lines_out))
    f.write("\n")
    f.write(mid)
    f.write("\n".join(name_lines))
    f.write("\n")
    f.write(footer)

print(f"Wrote {DST}: {len(seen)} commands")
