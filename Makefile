PYTHON ?= python3

.PHONY: test check run dashboard
test:
	PYTHONPATH=src $(PYTHON) -m unittest discover -s tests -v
	PYTHONPATH=src:. $(PYTHON) -m unittest discover -s selfimprove -p "test_*.py" -t . -v
check:
	$(PYTHON) -m compileall -q src tests
	node --check src/income_agent/static/app.js
run:
	./agent worker
dashboard:
	./agent dashboard
