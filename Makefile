.PHONY: install run test lint format typecheck check key

install:
	python -m pip install -e ".[dev]"

run:
	python -m tg_parser_bot

test:
	pytest

lint:
	ruff check .

format:
	ruff format .
	ruff check --fix .

typecheck:
	mypy src

check: lint typecheck test

key:
	python -m tg_parser_bot.keygen
