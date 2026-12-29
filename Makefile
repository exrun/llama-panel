VERSION := $(shell python3 -c "import sys; sys.path.insert(0,'.'); import llama_panel; print(llama_panel.__version__)")
PREFIX ?= $(HOME)/.local
DESTDIR ?=
PYTHON ?= python3
LINUX_PKG := packaging/linux

.PHONY: run check test lint install uninstall deb tarball clean

run:
	$(PYTHON) -m llama_panel

check:
	$(PYTHON) -m compileall -q llama_panel

test:
	$(PYTHON) -m pytest -q

lint:
	$(PYTHON) -m ruff check .
	$(PYTHON) -m ruff format --check .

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

deb:
	bash $(LINUX_PKG)/build_deb.sh

tarball:
	rm -rf dist/stage
	install -d dist/stage/llama-panel-$(VERSION)/bin \
		dist/stage/llama-panel-$(VERSION)/lib/llama-panel \
		dist/stage/llama-panel-$(VERSION)/share/applications \
		dist/stage/llama-panel-$(VERSION)/share/icons/hicolor/scalable/apps
	cp -r llama_panel dist/stage/llama-panel-$(VERSION)/lib/llama-panel/llama_panel
	find dist/stage -name '__pycache__' -type d -prune -exec rm -rf {} +
	find dist/stage -name '*.pyc' -delete
	install -m 0755 $(LINUX_PKG)/launcher-relocatable.sh dist/stage/llama-panel-$(VERSION)/bin/llama-panel
	install -m 0644 $(LINUX_PKG)/llama-panel.desktop dist/stage/llama-panel-$(VERSION)/share/applications/llama-panel.desktop
	install -m 0644 $(LINUX_PKG)/llama-panel.svg dist/stage/llama-panel-$(VERSION)/share/icons/hicolor/scalable/apps/llama-panel.svg
	tar -C dist/stage -czf dist/llama-panel-$(VERSION)-linux.tar.gz llama-panel-$(VERSION)
	rm -rf dist/stage
	@echo "Built: dist/llama-panel-$(VERSION)-linux.tar.gz"

clean:
	rm -rf dist build *.egg-info .pytest_cache .ruff_cache
	find llama_panel tests -name '__pycache__' -type d -prune -exec rm -rf {} +
