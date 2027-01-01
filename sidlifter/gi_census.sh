#!/bin/sh
# Census of a gi_regen.sh output directory as JSON on stdout, with the installed c-clearly
# (WE=DIR: that checkout's out/venv): gi_census.sh GI_CHECKOUT DIR
we=${WE:+$WE/out/venv/bin/}
"${we}c-clearly" census --json "$2"/*.c -I "$2" -I "$1/sidlifter/c64" 2>/dev/null
