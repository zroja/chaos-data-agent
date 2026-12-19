.PHONY: setup lake test dbt eval-stub

setup:
	pip install -e ".[dev]"

lake:
	chaos-agent generate

test:
	pytest -q

dbt: lake
	dbt build --project-dir dbt --profiles-dir dbt

eval-stub:
	chaos-agent eval --model stub --cache off
