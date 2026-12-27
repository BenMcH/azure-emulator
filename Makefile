SERVICES := servicebus keyvault appconfig blob queues tables files cosmos
PYTHON := .venv/bin/python

.PHONY: test setup $(addprefix test-,$(SERVICES)) $(addprefix run-,$(SERVICES))

test: $(addprefix test-,$(SERVICES))

setup: .venv/.test-deps

.venv/.test-deps: requirements-test.txt
	test -x $(PYTHON) || uv venv --python 3.12 .venv
	uv pip install --python $(PYTHON) -r $<
	touch $@

$(addprefix test-,$(SERVICES)): test-%: setup
	$(PYTHON) -m pytest -q $*/tests

$(addprefix run-,$(SERVICES)): run-%:
	cd $* && bash run.sh

.PHONY: test-monolith
test-monolith: setup
	TEST_COSMOS_PORT=$${COSMOS_PORT:-8081} TEST_KEYVAULT_PORT=$${KEYVAULT_PORT:-8443} TEST_SERVICEBUS_PORT=$${SERVICEBUS_PORT:-5672} TEST_BLOB_PORT=$${BLOB_PORT:-10000} TEST_TABLES_PORT=$${TABLES_PORT:-10002} TEST_FILES_PORT=$${FILES_PORT:-10003} TEST_QUEUES_PORT=$${QUEUES_PORT:-10001} TEST_APPCONFIG_PORT=$${APPCONFIG_PORT:-18082} $(PYTHON) -m pytest -q cosmos/tests queues/tests appconfig/tests files/tests tables/tests blob/tests tests servicebus/tests keyvault/tests
