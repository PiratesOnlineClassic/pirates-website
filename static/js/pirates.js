/*
 * Pirates Online Classic - small, dependency free page helpers.
 *
 *   mobile menu    the .nav-toggle button opens and closes #site-nav-menu.
 *   live filter    <input data-filter="#list" data-filter-items=".item" data-filter-empty="#none">
 *                  hides items whose text doesn't contain what was typed. Items inside
 *                  [data-filter-group] elements hide the whole group when none match, and
 *                  <details> items that match are opened while a search is active.
 *   your system    elements with data-os="windows|mac|linux" get .is-detected (and their
 *                  [data-os-badge] child is unhidden) when they match the visitor's OS.
 *   copy buttons   <button data-copy="#element-id"> copies that element's text or value.
 */
(function () {
    'use strict';

    function ready(fn) {
        if (document.readyState !== 'loading') {
            fn();
        } else {
            document.addEventListener('DOMContentLoaded', fn);
        }
    }

    function setupMenu() {
        var toggle = document.querySelector('.nav-toggle');
        var menu = document.getElementById(toggle ? toggle.getAttribute('aria-controls') : '');
        if (!toggle || !menu) {
            return;
        }

        function setOpen(open, focusToggle) {
            menu.classList.toggle('open', open);
            toggle.setAttribute('aria-expanded', open ? 'true' : 'false');
            document.body.classList.toggle('nav-open', open);
            if (!open && focusToggle) {
                toggle.focus();
            }
        }

        toggle.addEventListener('click', function () {
            setOpen(toggle.getAttribute('aria-expanded') !== 'true');
        });

        document.addEventListener('keydown', function (event) {
            if (event.key === 'Escape' && menu.classList.contains('open')) {
                setOpen(false, true);
            }
        });

        document.addEventListener('click', function (event) {
            if (menu.classList.contains('open') && !menu.contains(event.target) && !toggle.contains(event.target)) {
                setOpen(false);
            }
        });

        // close the drawer when the window grows back to the desktop layout:
        if (window.matchMedia) {
            var desktop = window.matchMedia('(min-width: 961px)');
            var onChange = function (query) {
                if (query.matches) {
                    setOpen(false);
                }
            };
            if (desktop.addEventListener) {
                desktop.addEventListener('change', onChange);
            } else if (desktop.addListener) {
                desktop.addListener(onChange);
            }
        }
    }

    function normalize(text) {
        return (text || '').toLowerCase().replace(/\s+/g, ' ').trim();
    }

    function setupFilters() {
        var inputs = document.querySelectorAll('input[data-filter]');
        Array.prototype.forEach.call(inputs, function (input) {
            var scope = document.querySelector(input.getAttribute('data-filter'));
            if (!scope) {
                return;
            }

            var items = scope.querySelectorAll(input.getAttribute('data-filter-items') || '[data-filter-item]');
            var groups = scope.querySelectorAll('[data-filter-group]');
            var empty = document.querySelector(input.getAttribute('data-filter-empty') || '');
            var status = document.querySelector(input.getAttribute('data-filter-status') || '');
            var wasOpen = [];
            Array.prototype.forEach.call(items, function (item, index) {
                wasOpen[index] = item.tagName === 'DETAILS' && item.open;
            });

            function apply() {
                var terms = normalize(input.value).split(' ').filter(Boolean);
                var shown = 0;

                Array.prototype.forEach.call(items, function (item, index) {
                    var text = normalize(item.textContent);
                    var match = terms.every(function (term) { return text.indexOf(term) !== -1; });
                    item.hidden = !match;
                    if (match) {
                        shown++;
                    }
                    if (item.tagName === 'DETAILS') {
                        item.open = terms.length ? match : wasOpen[index];
                    }
                });

                Array.prototype.forEach.call(groups, function (group) {
                    var visible = group.querySelectorAll(input.getAttribute('data-filter-items') || '[data-filter-item]');
                    group.hidden = !Array.prototype.some.call(visible, function (item) { return !item.hidden; });
                });

                if (empty) {
                    empty.hidden = shown !== 0;
                }
                if (status) {
                    status.textContent = terms.length ? (shown === 1 ? '1 answer found' : shown + ' answers found') : '';
                }
            }

            input.addEventListener('input', apply);
            input.addEventListener('search', apply);
            if (input.value) {
                apply();
            }
        });
    }

    function detectOS() {
        var platform = ((navigator.userAgentData && navigator.userAgentData.platform) || navigator.platform || '').toLowerCase();
        var agent = (navigator.userAgent || '').toLowerCase();
        if (/android|iphone|ipad|ipod/.test(agent)) {
            return '';
        }
        if (platform.indexOf('win') !== -1 || agent.indexOf('windows') !== -1) {
            return 'windows';
        }
        if (platform.indexOf('mac') !== -1 || agent.indexOf('mac os') !== -1) {
            return 'mac';
        }
        if (platform.indexOf('linux') !== -1 || agent.indexOf('linux') !== -1) {
            return 'linux';
        }
        return '';
    }

    function setupOSDetection() {
        var os = detectOS();
        if (!os) {
            return;
        }

        Array.prototype.forEach.call(document.querySelectorAll('[data-os="' + os + '"]'), function (element) {
            element.classList.add('is-detected');
            var badge = element.querySelector('[data-os-badge]');
            if (badge) {
                badge.hidden = false;
            }
        });
    }

    function setupCopyButtons() {
        Array.prototype.forEach.call(document.querySelectorAll('[data-copy]'), function (button) {
            button.addEventListener('click', function () {
                var source = document.querySelector(button.getAttribute('data-copy'));
                if (!source || !navigator.clipboard) {
                    return;
                }

                var text = source.value !== undefined ? source.value : source.textContent;
                var label = button.textContent;
                navigator.clipboard.writeText(text.trim()).then(function () {
                    button.textContent = 'Copied!';
                    setTimeout(function () { button.textContent = label; }, 2000);
                });
            });
        });
    }

    ready(function () {
        setupMenu();
        setupFilters();
        setupOSDetection();
        setupCopyButtons();
    });
})();
