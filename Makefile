VERSION := $(shell python3 -c "import sys; sys.path.insert(0,'.'); import llama_panel; print(llama_panel.__version__)")
PREFIX ?= $(HOME)/.local
DESTDIR ?=
PYTHON ?= python3
LINUX_PKG := packaging/linux

.PHONY: run check test lint install uninstall bundle deb tarball clean

run:
	$(PYTHON) -m llama_panel

check:
	$(PYTHON) -m compileall -q llama_panel

test:
	$(PYTHON) -m pytest -q

lint:
	$(PYTHON) -m ruff check .
	$(PYTHON) -m ruff format --check .

# Source install (needs PySide6-Essentials available to python3; used by the Arch PKGBUILD / dev).
install:
	install -d $(DESTDIR)$(PREFIX)/lib/llama-panel $(DESTDIR)$(PREFIX)/bin \
		$(DESTDIR)$(PREFIX)/share/applications \
		$(DESTDIR)$(PREFIX)/share/icons/hicolor/scalable/apps
	rm -rf $(DESTDIR)$(PREFIX)/lib/llama-panel/llama_panel
	cp -r llama_panel $(DESTDIR)$(PREFIX)/lib/llama-panel/llama_panel
	find $(DESTDIR)$(PREFIX)/lib/llama-panel -name '__pycache__' -type d -prune -exec rm -rf {} +
	find $(DESTDIR)$(PREFIX)/lib/llama-panel -name '*.pyc' -delete
	sed 's|__LIBDIR__|$(PREFIX)/lib/llama-panel|g' $(LINUX_PKG)/launcher.sh > $(DESTDIR)$(PREFIX)/bin/llama-panel
	chmod 0755 $(DESTDIR)$(PREFIX)/bin/llama-panel
	install -m 0644 $(LINUX_PKG)/llama-panel.desktop $(DESTDIR)$(PREFIX)/share/applications/llama-panel.desktop
	install -m 0644 $(LINUX_PKG)/llama-panel.svg $(DESTDIR)$(PREFIX)/share/icons/hicolor/scalable/apps/llama-panel.svg
	@echo "Installed to $(PREFIX). Run: llama-panel"

uninstall:
	rm -rf $(DESTDIR)$(PREFIX)/lib/llama-panel
	rm -f $(DESTDIR)$(PREFIX)/bin/llama-panel
	rm -f $(DESTDIR)$(PREFIX)/share/applications/llama-panel.desktop
	rm -f $(DESTDIR)$(PREFIX)/share/icons/hicolor/scalable/apps/llama-panel.svg

# Self-contained PyInstaller bundle: dist/llama-panel/
bundle:
	$(PYTHON) -m PyInstaller --noconfirm --clean packaging/llama-panel.spec

deb: bundle
	bash $(LINUX_PKG)/build_deb.sh

tarball: bundle
	tar -C dist -czf dist/llama-panel-$(VERSION)-linux-x86_64.tar.gz llama-panel
	@echo "Built: dist/llama-panel-$(VERSION)-linux-x86_64.tar.gz"

clean:
	rm -rf dist build *.egg-info .pytest_cache .ruff_cache
	find llama_panel tests -name '__pycache__' -type d -prune -exec rm -rf {} +
