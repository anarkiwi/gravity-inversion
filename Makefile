TUNES := $(sort $(dir $(wildcard tunes/*/Makefile)))

all check fixture clean psid liftcheck:
	for t in $(TUNES); do $(MAKE) -C $$t $@ || exit 1; done

test: all
	python3 -m pytest -n auto --durations=25 --cov=tools --cov=tunes --cov-report=term-missing

fixture songs-smoke: gt2

gt2:
	python3 tools/gtfixture.py

songs-smoke:
	PYTHONPATH=tools python3 tools/gensongs.py smoke out/songs-smoke

discovery: psid
	python3 tools/readability.py
	python3 tools/discovery.py out/readability/*.c --json out/discovery.json

readability: discovery
	virtuous-cycles -m readability check $(if $(AGAINST),--against $(AGAINST))

gate:
	sh tools/gate.sh $(AGAINST)

prg: all
	virtuous-cycles -m prg check $(if $(AGAINST),--against $(AGAINST))

codemetrics: psid
	$(if $(HAND),CODEMETRICS_HAND=$(abspath $(HAND)) )virtuous-cycles -m codemetrics check $(if $(AGAINST),--against $(AGAINST))

lint:
	clang-format --style=LLVM --dry-run -Werror $(wildcard tunes/*/src/*.[ch])
	black --check tools tests tunes
	pylint tools tests tunes
	pysayme check --behaviour

.PHONY: discovery gt2 all check fixture clean psid liftcheck test lint readability prg codemetrics songs-smoke gate
