# Shared rules for tunes/<name>/Makefile. A tune sets FIXTURE, URL and MD5; with
# GEN set before the include, also PSID and CHECK_ARGS (its sidtrace comparison), and
# LIFTCHECK_ARGS where liftcheck's play calls are not the song's HVSC length.
ROOT := $(abspath $(dir $(lastword $(MAKEFILE_LIST))))
FIX := $(ROOT)/fixtures
B := build
ifeq ($(origin CC),default)
CC := mos-c64-clang
endif
MOSCFG := $(ROOT)/sidlifter/c64/mos.cfg
CFLAGS := --config=$(MOSCFG) -Wall -Wextra -Werror
PY := PYTHONPATH=$(ROOT)$(if $(PYTHONPATH),:$(PYTHONPATH)) python3
UNIT := -flto -Xclang -disable-llvm-passes -c
MERGE := -flto -r -nostdlib -Wl,--lto-O0,--lto-emit-llvm
DRIVER := $(ROOT)/sidlifter/c64/driver.c $(ROOT)/sidlifter/c64/driver.h $(MOSCFG)
SONGLENGTHS := $(FIX)/DOCUMENTS/Songlengths.md5
SONGLENGTHS_URL := https://www.hvsc.c64.org/download/C64Music/DOCUMENTS/Songlengths.md5
SONGLENGTHS_MD5 := 44943c7ba2dcdd04cf2ddd169244d0c5
HVSC := https://www.hvsc.c64.org/download/C64Music

# $(call fetch,file,url,md5)
define fetch
	@test "$(FIXTURECACHE_OFFLINE)" != 1 || { echo "Missing local fixture: $(1)" >&2; exit 1; }
	mkdir -p $(dir $(1))
	curl -fsSL -o $(1).tmp '$(2)'
	echo '$(3)  $(1).tmp' | md5sum -c --quiet
	mv $(1).tmp $(1)
endef

# $(call mosbuild,out.prg,include dir,sources): C64 PRG with the shared driver
define mosbuild
	$(CC) $(CFLAGS) $(CFLAGS_TUNE) -I$(2) -I$(ROOT)/sidlifter/c64 -o $(1) $(3) $(ROOT)/sidlifter/c64/driver.c
endef

fixture: $(FIX)/$(FIXTURE)

.PHONY: verify-fixture
verify-fixture:
	echo '$(MD5)  $(FIX)/$(FIXTURE)' | md5sum -c --quiet
	echo '$(SONGLENGTHS_MD5)  $(SONGLENGTHS)' | md5sum -c --quiet

# The PSID the generated translation is lifted from.
psid: $(PSID)

$(FIX)/$(FIXTURE):
	$(call fetch,$@,$(URL),$(MD5))

$(SONGLENGTHS):
	$(call fetch,$@,$(SONGLENGTHS_URL),$(SONGLENGTHS_MD5))

ifdef GEN
TUNE := $(notdir $(CURDIR))

all: $(B)/gen.prg gen-songs

# The PRG of each song but the start song (sidlifter/transliterate.py song_build), listed in
# $(B)/songs, each built with its own header; a sub-make builds them by the pattern rules below.
SONG_PRGS = $$(sed 's,.*,$(B)/song&/gen.prg,' $(B)/songs 2>/dev/null)

# The installed lifter's identity, rewritten only when it changes: a pin or wheel change
# regenerates the C.
$(B)/lifter.stamp: FORCE
	$(PY) -m sidlifter.lifterstamp $@

LIFT_TOOLS := transliterate reading playernames wordstores playerlayout tablesources \
              archive_access emitmetrics mosviews moswindows mosio

# The translation units of one lift a player from the start state of every song it plays: the
# start song's listed in $(B)/gen/units beside its header; every other song's units and header
# in its own build directory's gen, those songs listed in $(B)/songs, and those of another
# player, with their lift's overruns.json, song_data.json and reads.json, in $(B)/players. TABLES (detected, none or a
# declared layout's JSON path, relative to the tune's directory) chooses the lift's tables;
# LIFT_ARGS its scope (every call unless --scope length or --calls asks: docs/scope.md), the
# documented lengths those of $(FIX).
$(B)/gen/units $(B)/gen/$(TUNE).h $(B)/gen/cgen_trap.c $(B)/gen/overruns.json $(B)/gen/song_data.json $(B)/gen/reads.json &: $(PSID) $(addprefix $(ROOT)/sidlifter/,$(addsuffix .py,$(LIFT_TOOLS))) $(B)/lifter.stamp $(SONGLENGTHS)
	$(PY) -m sidlifter.transliterate $< $(B)/gen --header $(TUNE).h --list $(B)/gen/units --overruns $(B)/gen/overruns.json \
	  --song-data $(B)/gen/song_data.json --reads $(B)/gen/reads.json --song-builds $(B) --hvsc $(FIX) $(LIFT_ARGS) $(READING_ARGS) $(if $(TABLES),--tables $(TABLES))

# Each unit's bitcode with one song's header, left for the whole program's optimization, linked
# into one module (sidlifter/transliterate.py UNIT and MERGE): the PRG is optimized as one file is.
%/gen.bc: %/gen/units $(MOSCFG)
	for u in $$(cat $*/gen/units); do \
	  wrap=; if grep -Fq 'defined(GI_WRAP_POINTER)' "$$u"; then wrap="-fwrapv-pointer -DGI_WRAP_POINTER"; fi; \
	  $(CC) $(CFLAGS) $(CFLAGS_TUNE) -I$*/gen -I$(ROOT)/sidlifter/c64 $(UNIT) $$wrap -o $$u.bc $$u || exit 1; \
	done
	$(CC) $(MERGE) -o $@ $$(sed 's/$$/.bc/' $*/gen/units)

%/gen.prg: %/gen.bc $(B)/gen/cgen_trap.c $(DRIVER)
	$(call mosbuild,$@,$*/gen,$< $(B)/gen/cgen_trap.c)

gen-songs: $(B)/gen/units
	+@s="$(SONG_PRGS)"; [ -z "$$s" ] || $(MAKE) --no-print-directory $$s

check: check-gen

# The hand C at -O0: each C read of its data is one load (tests/test_eventlog.py).
all: $(B)/hand-O0.prg

.PHONY: hand
hand: $(B)/hand-O0.prg $(B)/$(TUNE).prg

$(B)/hand-O0.prg: src/$(TUNE).c $(B)/$(TUNE)_data.h $(DRIVER)
	$(CC) -O0 -Wall -Wextra -Werror $(CFLAGS_TUNE) -I$(B) -I$(ROOT)/sidlifter/c64 -o $@ $< $(ROOT)/sidlifter/c64/driver.c

# Each song the comparison picks against its own PRG.
check-gen: $(B)/gen.prg gen-songs $(B)/gen/overruns.json $(B)/gen/song_data.json $(B)/gen/reads.json
	$(PY) -m sidlifter.sidtrace $(PSID) $< $(CHECK_ARGS) --overruns $(B)/gen/overruns.json \
	  --song-data $(B)/gen/song_data.json --reads $(B)/gen/reads.json \
	  $$(sed 's,.*,--song-prg & $(B)/song&/gen.prg,' $(B)/songs 2>/dev/null) \
	  $$(sed 's,.*,--song-lift & $(B)/song&/gen,' $(B)/players 2>/dev/null)

# The lift judged by sidlifter/liftcheck.py in $(B)/liftcheck: no unbounded access, no unmirrored
# store, -Werror clean, and the replay, play's orbit and the overrun effects OK.
LIFTCHECK_ARGS ?= --hvsc $(FIX)
liftcheck: $(PSID) $(SONGLENGTHS)
	$(PY) -m sidlifter.liftcheck $(PSID) $(B)/liftcheck $(LIFTCHECK_ARGS) --json $(B)/liftcheck.json

.PHONY: check-gen gen-songs liftcheck
endif

clean:
	rm -rf $(B)

.PHONY: all check fixture clean psid FORCE
FORCE:
