(function () {
    const statusEl = document.getElementById("reads-status");
    const statsEl = document.getElementById("reads-stats");
    const navEl = document.getElementById("reads-year-nav");
    const rootEl = document.getElementById("reads-root");
    const filterBtn = document.getElementById("reads-five-star");
    const yearSelect = document.getElementById("reads-year-select");
    const mobileQuery = window.matchMedia("(max-width: 640px)");

    let books = [];
    let fiveStarOnly = false;
    let selectedYear = "all";

    function isMobile() {
        return mobileQuery.matches;
    }

    function formatRating(rating) {
        if (!rating) return "";
        return Number.isInteger(rating) ? String(rating) : String(rating);
    }

    function starsMarkup(rating) {
        if (!rating) {
            return '<div class="reads-rating"><span class="unrated">Unrated</span></div>';
        }
        const stars = [];
        for (let i = 1; i <= 5; i += 1) {
            stars.push(rating >= i - 0.25 ? "<span>★</span>" : '<span class="empty">★</span>');
        }
        const label = Number.isInteger(rating) ? "" : ` <span class="unrated">${formatRating(rating)}</span>`;
        return `<div class="reads-rating" aria-label="${formatRating(rating)} out of 5 stars">${stars.join("")}${label}</div>`;
    }

    function coverMarkup(book) {
        if (book.cover) {
            return `<img src="${book.cover}" alt="" loading="lazy" decoding="async">`;
        }
        return `<div class="reads-fallback"><strong>${escapeHtml(book.title)}</strong><span>${escapeHtml(book.author)}</span></div>`;
    }

    function escapeHtml(value) {
        return String(value || "")
            .replace(/&/g, "&amp;")
            .replace(/</g, "&lt;")
            .replace(/>/g, "&gt;")
            .replace(/"/g, "&quot;");
    }

    function ratingValue(book) {
        return book.rating ? Number(book.rating) : 0;
    }

    function sortByTopRated(list) {
        return [...list].sort((a, b) => {
            const ratingDiff = ratingValue(b) - ratingValue(a);
            if (ratingDiff) return ratingDiff;
            return String(b.dateRead || "").localeCompare(String(a.dateRead || ""));
        });
    }

    function groupBooks(list) {
        const groups = new Map();
        list.forEach((book) => {
            if (!book.year) return;
            const key = String(book.year);
            if (!groups.has(key)) groups.set(key, []);
            groups.get(key).push(book);
        });
        return [...groups.keys()]
            .sort((a, b) => Number(b) - Number(a))
            .map((key) => ({
                key,
                books: isMobile() ? sortByTopRated(groups.get(key)) : groups.get(key),
            }));
    }

    function ratedBooks() {
        const dated = books.filter((book) => book.year);
        return fiveStarOnly ? dated.filter((book) => book.rating === 5) : dated;
    }

    function visibleBooks() {
        const list = ratedBooks();
        if (isMobile() && selectedYear !== "all") {
            return list.filter((book) => String(book.year) === selectedYear);
        }
        return list;
    }

    function renderYearSelect(groups) {
        const options = ['<option value="all">All years</option>'].concat(
            groups.map((group) => `<option value="${group.key}">${group.key} (${group.books.length})</option>`)
        );
        yearSelect.innerHTML = options.join("");
        const stillValid = selectedYear === "all" || groups.some((group) => group.key === selectedYear);
        selectedYear = stillValid ? selectedYear : "all";
        yearSelect.value = selectedYear;
    }

    function render() {
        const countGroups = groupBooks(ratedBooks());
        renderYearSelect(countGroups);

        const list = visibleBooks();
        const groups = groupBooks(list);
        statsEl.textContent = fiveStarOnly
            ? `${list.length} five-star ${list.length === 1 ? "read" : "reads"}`
            : `${list.length} books · ${groups.length} years`;

        navEl.innerHTML = groups
            .map((group) => `<a href="#year-${group.key}" data-year="${group.key}">${group.key} <span>${group.books.length}</span></a>`)
            .join("");

        if (!groups.length) {
            rootEl.innerHTML = '<p class="reads-empty">No books match this filter.</p>';
            return;
        }

        rootEl.innerHTML = groups
            .map((group) => {
                const pages = group.books.reduce((sum, book) => sum + (book.pages || 0), 0);
                const meta = pages
                    ? `${group.books.length} books · ${pages.toLocaleString()} pages`
                    : `${group.books.length} books`;
                const cards = group.books
                    .map((book) => {
                        return `<a class="reads-card" href="${book.goodreadsUrl}" target="_blank" rel="noopener noreferrer">
                            <div class="reads-cover">${coverMarkup(book)}</div>
                            <div class="reads-meta">
                                <div class="reads-title">${escapeHtml(book.title)}</div>
                                <div class="reads-author">${escapeHtml(book.author)}</div>
                                ${starsMarkup(book.rating)}
                            </div>
                        </a>`;
                    })
                    .join("");
                return `<section class="reads-year" id="year-${group.key}">
                    <div class="reads-year-head">
                        <h2>${group.key}</h2>
                        <div class="reads-year-meta">${meta}</div>
                    </div>
                    <div class="reads-grid">${cards}</div>
                </section>`;
            })
            .join("");

        observeYears();
    }

    navEl.addEventListener("click", function (event) {
        const link = event.target.closest("a[data-year]");
        if (!link) return;
        const section = document.getElementById("year-" + link.dataset.year);
        if (!section) return;
        event.preventDefault();
        section.scrollIntoView({ behavior: "smooth", block: "start" });
    });

    function observeYears() {
        const links = [...navEl.querySelectorAll("a")];
        const sections = [...rootEl.querySelectorAll(".reads-year")];
        if (!("IntersectionObserver" in window) || !sections.length) return;
        const observer = new IntersectionObserver(
            (entries) => {
                const visible = entries
                    .filter((entry) => entry.isIntersecting)
                    .sort((a, b) => b.intersectionRatio - a.intersectionRatio)[0];
                if (!visible) return;
                const id = visible.target.id.replace("year-", "");
                links.forEach((link) => link.classList.toggle("is-active", link.dataset.year === id));
            },
            { rootMargin: "-20% 0px -65% 0px", threshold: [0.1, 0.25, 0.5] }
        );
        sections.forEach((section) => observer.observe(section));
    }

    filterBtn.addEventListener("click", function () {
        fiveStarOnly = !fiveStarOnly;
        filterBtn.setAttribute("aria-pressed", fiveStarOnly ? "true" : "false");
        render();
    });

    yearSelect.addEventListener("change", function () {
        selectedYear = yearSelect.value || "all";
        render();
    });

    mobileQuery.addEventListener("change", function () {
        render();
    });

    fetch("data/reads.json")
        .then((response) => {
            if (!response.ok) throw new Error("Could not load reads");
            return response.json();
        })
        .then((payload) => {
            books = Array.isArray(payload.books) ? payload.books : [];
            statusEl.hidden = true;
            render();
        })
        .catch(() => {
            statusEl.textContent = "The reading list could not be loaded.";
        });
})();
