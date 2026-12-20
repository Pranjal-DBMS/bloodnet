
"use strict";

(function () {

    function initializeNavigation() {

        const toggle = document.getElementById(
            "mobile-menu-toggle"
        );

        const sidebar = document.getElementById(
            "app-sidebar"
        );

        const shell = document.querySelector(".shell");

        const mobileViewport = window.matchMedia(
            "(max-width: 900px)"
        );

        const storageKey = "bloodnet-sidebar-collapsed";

        let desktopCollapsed = false;

        let mobileOpen = false;


        // Read saved desktop preference

        try {

            desktopCollapsed =
                localStorage.getItem(storageKey) === "true";

        } catch (error) {

            desktopCollapsed = false;

        }


        // Update sidebar layout

        function updateSidebar() {

            if (!toggle || !sidebar || !shell) {
                return;
            }

            const isMobile = mobileViewport.matches;

            const isOpen = isMobile
                ? mobileOpen
                : !desktopCollapsed;

            shell.classList.toggle(
                "sidebar-collapsed",
                !isOpen
            );

            sidebar.classList.toggle(
                "is-open",
                isMobile && isOpen
            );

            toggle.setAttribute(
                "aria-expanded",
                String(isOpen)
            );

            toggle.setAttribute(
                "aria-label",
                isOpen
                    ? "Hide sidebar"
                    : "Show sidebar"
            );

            toggle.title = isOpen
                ? "Hide sidebar"
                : "Show sidebar";

            sidebar.setAttribute(
                "aria-hidden",
                String(!isOpen)
            );

            sidebar.inert = !isOpen;

        }


        // Desktop and mobile toggle

        if (toggle && sidebar && shell) {

            toggle.addEventListener("click", () => {

                if (mobileViewport.matches) {

                    mobileOpen = !mobileOpen;

                } else {

                    desktopCollapsed = !desktopCollapsed;

                    try {

                        localStorage.setItem(
                            storageKey,
                            String(desktopCollapsed)
                        );

                    } catch (error) {

                        // Sidebar still works without storage.

                    }

                }

                updateSidebar();

            });


            // Close mobile menu after navigation

            sidebar.addEventListener("click", (event) => {

                const link = event.target.closest("a");

                if (link && mobileViewport.matches) {

                    mobileOpen = false;

                    updateSidebar();

                }

            });


            // Close mobile menu on outside click

            document.addEventListener("click", (event) => {

                if (
                    mobileViewport.matches &&
                    mobileOpen &&
                    !sidebar.contains(event.target) &&
                    !toggle.contains(event.target)
                ) {

                    mobileOpen = false;

                    updateSidebar();

                }

            });


            // Escape key support

            document.addEventListener("keydown", (event) => {

                if (event.key !== "Escape") {
                    return;
                }

                const isOpen = mobileViewport.matches
                    ? mobileOpen
                    : !desktopCollapsed;

                if (!isOpen) {
                    return;
                }

                if (mobileViewport.matches) {

                    mobileOpen = false;

                } else {

                    desktopCollapsed = true;

                    try {

                        localStorage.setItem(
                            storageKey,
                            "true"
                        );

                    } catch (error) {

                        // Storage is optional.

                    }

                }

                updateSidebar();

                toggle.focus();

            });


            // Responsive breakpoint changes

            function handleViewportChange() {

                mobileOpen = false;

                updateSidebar();

            }

            if (mobileViewport.addEventListener) {

                mobileViewport.addEventListener(
                    "change",
                    handleViewportChange
                );

            } else {

                mobileViewport.addListener(
                    handleViewportChange
                );

            }

            updateSidebar();

        }

    }


   // Password visibility using direct event binding

    function initializePasswordToggles() {

        const buttons = document.querySelectorAll(
            "[data-password-target]"
        );

        buttons.forEach((button) => {

            // Prevent duplicate event binding

            if (button.dataset.passwordInitialized === "true") {
                return;
            }

            const input = document.getElementById(
                button.dataset.passwordTarget
            );

            if (!input) {
                return;
            }

            button.dataset.passwordInitialized = "true";

            button.addEventListener("click", (event) => {

                event.preventDefault();

                event.stopImmediatePropagation();

                const showPassword = input.type === "password";

                input.type = showPassword
                    ? "text"
                    : "password";

                button.textContent = showPassword
                    ? "Hide"
                    : "Show";

                button.setAttribute(
                    "aria-label",
                    showPassword
                        ? "Hide password"
                        : "Show password"
                );

                button.setAttribute(
                    "aria-pressed",
                    String(showPassword)
                );

            }, true);

        });

    }


    // Initialize safely regardless of script loading time

    function initializeUI() {

        initializeNavigation();

        initializePasswordToggles();

    }

    if (document.readyState === "loading") {

        document.addEventListener(
            "DOMContentLoaded",
            initializeUI
        );

    } else {

        initializeUI();

    }

    // Initialize password controls after HTMX updates

    document.addEventListener(
        "htmx:afterSwap",
        initializePasswordToggles
    );

})();
