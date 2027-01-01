TUNES := $(sort $(dir $(wildcard tunes/*/Makefile)))

all clean psid liftcheck hand:
	for t in $(TUNES); do $(MAKE) -C $$t $@ || exit 1; done

CHECKS := $(addsuffix check,$(TUNES))
.PHONY: $(CHECKS) tune-fixtures
check: $(CHECKS)

$(CHECKS): | tune-fixtures
	$(MAKE) -C $(@D) check

tune-fixtures:
	for t in $(TUNES); do $(MAKE) -C $$t fixture || exit 1; done

TEST = python3 -m pytest -p no:pysayme -n auto --dist loadgroup --durations=25 --cov=sidlifter --cov=tunes
AUDIT_DIR ?= out/strain
REPLAY_SECONDS ?= 300

test: all
	$(TEST) --cov-report=term-missing --cov-fail-under=86

.PHONY: test-public test-library
test-public:
	FIXTURECACHE_OFFLINE=1 python3 -m pytest -p no:pysayme -n auto --dist=worksteal \
		--cov=sidlifter --cov=tunes --cov-fail-under=86 --durations=25 -m "not local_library" tests

test-library: export FIXTURECACHE_OFFLINE=1
test-library:
	python3 -m sidlifter.vtools check
	for t in $(TUNES); do $(MAKE) -C $$t verify-fixture || exit 1; done
	$(MAKE) gt2 check
	$(MAKE) test
	$(MAKE) readability codemetrics

.PHONY: hand test-tools test-tunes
test-tools: hand
	$(TEST) --cov-report= tests

test-tunes: check
	$(TEST) --cov-report= tunes

test-audit: all
	mkdir -p $(AUDIT_DIR)
	$(TEST) --cov-branch --cov-context=test --strain --strain-warn-only \
		--strain-cases=function --strain-compute --strain-compute-budget=$(REPLAY_SECONDS) \
		--strain-summary=$(AUDIT_DIR)/review.md --strain-report=$(AUDIT_DIR)/strain.json \
		--junitxml=$(AUDIT_DIR)/tests.xml

fixture: tune-fixtures
fixture songs-smoke: gt2

gt2:
	python3 -m sidlifter.gtfixture

songs-smoke:
	python3 -m sidlifter.gensongs smoke out/songs-smoke

discovery: psid
	python3 -m sidlifter.readability $(READING_ARGS)
	python3 -m sidlifter.discovery out/readability/*.c --json out/discovery.json

readability: discovery
	virtuous-cycles -m readability -m bytewise -m wordmath check $(if $(AGAINST),--against $(AGAINST))

gate:
	sh sidlifter/gate.sh $(AGAINST)

prg: all
	virtuous-cycles -m prg check $(if $(AGAINST),--against $(AGAINST))

codemetrics: psid
	$(if $(HAND),CODEMETRICS_HAND=$(abspath $(HAND)) )virtuous-cycles -m codemetrics check $(if $(AGAINST),--against $(AGAINST))

lint:
	clang-format --style=LLVM --dry-run -Werror $(wildcard tunes/*/src/*.[ch])
	black --check sidlifter tests tunes
	pylint sidlifter tests tunes
	pysayme check --behaviour

.PHONY: discovery gt2 all check fixture clean psid liftcheck test test-audit lint readability prg codemetrics songs-smoke gate
