PYTHON ?= python3
HOST ?= 127.0.0.1
PORT ?= 8000
SYMBOLS ?= BTC-USD

.PHONY: install test lint demo serve clean

install:
	$(PYTHON) -m pip install -e .

test:
	PYTHONPATH=src $(PYTHON) -m unittest discover -s tests -v

lint:
	$(PYTHON) -m ruff check src tests
	$(PYTHON) -m ruff format --check src tests

demo:
	PYTHONPATH=src $(PYTHON) -m lob demo

serve:
	PYTHONPATH=src $(PYTHON) -m lob serve --host $(HOST) --port $(PORT) --symbols $(SYMBOLS)

clean:
	rm -rf build dist .pytest_cache .mypy_cache .ruff_cache src/*.egg-info
	find . -type d -name __pycache__ -prune -exec rm -rf {} +
