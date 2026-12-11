.PHONY: serve test crash bench clean

serve:
	python -m khazna.cli serve

test:
	python -m unittest discover -s tests

crash:
	python -m khazna.cli crash-test

bench:
	python -m khazna.cli bench --ops 20000

clean:
	rm -f data/*.log data/*.compact
