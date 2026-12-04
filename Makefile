.PHONY: install backend frontend verify-vault

install:
	cd backend && python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
	cd frontend && npm ci

backend:
	cd backend && ./run.sh

frontend:
	cd frontend && npm run dev

verify-vault:
	cd backend && .venv/bin/python -m unittest discover -s tests -v
	cd backend && .venv/bin/python scripts/verify_image_migration.py
