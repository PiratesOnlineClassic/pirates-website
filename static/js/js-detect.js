// Marks the page as having JavaScript as early as possible, so the menu and other
// script-driven parts are laid out for it. Loaded from the head, an external file
// rather than inline so pages with a strict Content-Security-Policy allow it.
document.documentElement.className = document.documentElement.className.replace('no-js', 'js');
