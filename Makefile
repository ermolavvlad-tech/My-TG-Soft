.PHONY: install run test lint format typecheck check key setup doctor doctor-online

install:
	python -m pip install ".[dev]"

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

setup:
	python -m tg_parser_bot.setup

doctor:
	python -m tg_parser_bot.doctor

doctor-online:
	python -m tg_parser_bot.doctor --online
