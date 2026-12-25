.PHONY: verify unit integration e2e docker
.NOTPARALLEL:

verify: unit docker integration e2e

unit:
	mkdir -p build
	$(CXX) -std=c++20 -Isrc tests/money.cpp -o build/money-test
	./build/money-test

docker:
	docker build -t wallet-service:verify .

integration:
	python3 -m pytest -q tests/test_audit.py tests/test_readiness.py
	sh tests/api.sh
	sh tests/webhook.sh

e2e:
	sh tests/e2e.sh
