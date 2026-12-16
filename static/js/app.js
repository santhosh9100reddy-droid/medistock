// MediStock Interactive SaaS UI Controls

document.addEventListener("DOMContentLoaded", function () {
    // 1. Mobile sidebar toggle & backdrop
    const menuToggle = document.getElementById("menuToggle");
    const sidebar = document.getElementById("sidebar");
    const backdrop = document.getElementById("sidebarBackdrop");

    function closeSidebar() {
        if (sidebar) sidebar.classList.remove("open");
        if (backdrop) backdrop.classList.remove("show");
    }

    if (menuToggle && sidebar) {
        menuToggle.addEventListener("click", function () {
            sidebar.classList.toggle("open");
            if (backdrop) backdrop.classList.toggle("show");
        });
    }

    if (backdrop) {
        backdrop.addEventListener("click", closeSidebar);
    }

    // 2. Topbar quick-search "/" keyboard shortcut
    const topSearch = document.getElementById("globalSearchInput");
    document.addEventListener("keydown", function (event) {
        if (
            event.key === "/" &&
            topSearch &&
            document.activeElement.tagName !== "INPUT" &&
            document.activeElement.tagName !== "TEXTAREA" &&
            document.activeElement.tagName !== "SELECT"
        ) {
            event.preventDefault();
            topSearch.focus();
        }
    });

    // 3. Notification dropdown toggle
    const notifToggle = document.getElementById("notifToggle");
    const notifDropdown = document.getElementById("notifDropdown");

    if (notifToggle && notifDropdown) {
        notifToggle.addEventListener("click", function (event) {
            event.stopPropagation();
            notifDropdown.classList.toggle("open");
        });

        document.addEventListener("click", function (event) {
            if (!notifDropdown.contains(event.target) && event.target !== notifToggle) {
                notifDropdown.classList.remove("open");
            }
        });
    }

    // 4. Password visibility toggles
    document.querySelectorAll("[data-toggle-password]").forEach(function (button) {
        button.addEventListener("click", function () {
            const targetId = button.getAttribute("data-toggle-password");
            const input = document.getElementById(targetId);
            if (!input) return;

            if (input.type === "password") {
                input.type = "text";
                button.textContent = "Hide";
                button.setAttribute("aria-label", "Hide password");
            } else {
                input.type = "password";
                button.textContent = "Show";
                button.setAttribute("aria-label", "Show password");
            }
        });
    });

    // 5. Dismissible flash alerts
    document.querySelectorAll("[data-dismiss-alert]").forEach(function (btn) {
        btn.addEventListener("click", function () {
            const alert = btn.closest(".alert");
            if (alert) alert.remove();
        });
    });

    // 6. Generic modal helpers (Delete, Quick Stock Adjust, Bulk Import)
    function bindModalClose(modal) {
        if (!modal) return;
        modal.querySelectorAll("[data-close-modal]").forEach(function (btn) {
            btn.addEventListener("click", function () {
                modal.classList.remove("open");
            });
        });
        modal.addEventListener("click", function (event) {
            if (event.target === modal) {
                modal.classList.remove("open");
            }
        });
    }

    const deleteModal = document.getElementById("deleteModal");
    const deleteForm = document.getElementById("deleteConfirmForm");
    const deleteMedName = document.getElementById("deleteMedicineName");
    bindModalClose(deleteModal);

    document.querySelectorAll("[data-delete-url]").forEach(function (btn) {
        btn.addEventListener("click", function () {
            if (!deleteModal || !deleteForm) return;
            deleteForm.setAttribute("action", btn.getAttribute("data-delete-url"));
            if (deleteMedName) {
                deleteMedName.textContent = btn.getAttribute("data-medicine-name") || "this medicine";
            }
            deleteModal.classList.add("open");
        });
    });

    // 7. Quick Stock Adjust Modal
    const adjustModal = document.getElementById("adjustModal");
    const adjustForm = document.getElementById("adjustStockForm");
    const adjustMedName = document.getElementById("adjustMedicineName");
    const adjustCurrentQty = document.getElementById("adjustCurrentQty");
    const adjustActionInput = document.getElementById("adjustActionType");
    const adjustAmountLabel = document.getElementById("adjustAmountLabel");
    bindModalClose(adjustModal);

    function setAdjustMode(mode) {
        if (!adjustActionInput) return;
        adjustActionInput.value = mode;
        document.querySelectorAll("[data-adjust-tab]").forEach(function (tab) {
            tab.classList.toggle("active", tab.getAttribute("data-adjust-tab") === mode);
        });
        if (adjustAmountLabel) {
            if (mode === "add") adjustAmountLabel.textContent = "Units to Add";
            else if (mode === "remove") adjustAmountLabel.textContent = "Units to Dispense / Remove";
            else adjustAmountLabel.textContent = "New Exact Stock Count";
        }
    }

    document.querySelectorAll("[data-adjust-tab]").forEach(function (tab) {
        tab.addEventListener("click", function () {
            setAdjustMode(tab.getAttribute("data-adjust-tab"));
        });
    });

    function openAdjustModal(url, name, qty, defaultMode) {
        if (!adjustModal || !adjustForm) return;
        adjustForm.setAttribute("action", url);
        if (adjustMedName) adjustMedName.textContent = name;
        if (adjustCurrentQty) adjustCurrentQty.textContent = qty;
        setAdjustMode(defaultMode || "add");
        const amountEl = document.getElementById("adjustAmount");
        if (amountEl) amountEl.value = "";
        adjustModal.classList.add("open");
    }

    document.querySelectorAll("[data-adjust-url]").forEach(function (btn) {
        btn.addEventListener("click", function () {
            openAdjustModal(
                btn.getAttribute("data-adjust-url"),
                btn.getAttribute("data-medicine-name"),
                btn.getAttribute("data-current-qty"),
                btn.getAttribute("data-adjust-default") || "add"
            );
        });
    });

    // 8. Bulk CSV Import Modal
    const importModal = document.getElementById("importModal");
    const openImportBtn = document.getElementById("openImportModalBtn");
    bindModalClose(importModal);
    if (openImportBtn && importModal) {
        openImportBtn.addEventListener("click", function () {
            importModal.classList.add("open");
        });
    }

    // 9. Medicine Detail Slide-Over Drawer
    const detailDrawer = document.getElementById("detailDrawer");
    const drawerTitle = document.getElementById("drawerMedTitle");
    const drawerSub = document.getElementById("drawerMedSub");
    const drawerBody = document.getElementById("drawerBody");
    const drawerEditLink = document.getElementById("drawerEditLink");
    const drawerAdjustBtn = document.getElementById("drawerAdjustBtn");

    function closeDrawer() {
        if (detailDrawer) detailDrawer.classList.remove("open");
    }

    if (detailDrawer) {
        detailDrawer.querySelectorAll("[data-close-drawer]").forEach(function (btn) {
            btn.addEventListener("click", closeDrawer);
        });
        detailDrawer.addEventListener("click", function (event) {
            if (event.target === detailDrawer) closeDrawer();
        });
    }

    function escapeHtml(val) {
        const div = document.createElement("div");
        div.textContent = val == null ? "" : String(val);
        return div.innerHTML;
    }

    document.querySelectorAll("[data-detail-url]").forEach(function (trigger) {
        trigger.addEventListener("click", async function () {
            if (!detailDrawer || !drawerBody) return;
            const url = trigger.getAttribute("data-detail-url");
            drawerTitle.textContent = "Loading...";
            drawerSub.textContent = "Fetching medicine details";
            drawerBody.innerHTML = "<p class='empty-state'>Loading details...</p>";
            detailDrawer.classList.add("open");

            try {
                const resp = await fetch(url);
                if (!resp.ok) throw new Error("Failed to load");
                const data = await resp.json();
                const m = data.medicine;
                const movs = data.movements || [];

                drawerTitle.textContent = m.name;
                drawerSub.textContent = `${m.category} · Batch ${m.batch_number}`;
                if (drawerEditLink) drawerEditLink.setAttribute("href", `/edit-medicine/${m.id}`);
                if (drawerAdjustBtn) {
                    drawerAdjustBtn.onclick = function () {
                        closeDrawer();
                        openAdjustModal(`/adjust-stock/${m.id}`, m.name, m.quantity, "add");
                    };
                }

                const stockBadgeCls = m.stock_key === "out_of_stock" ? "badge-danger" : (m.stock_key === "low_stock" ? "badge-warning" : "badge-success");
                const expBadgeCls = m.expiry_key === "expired" ? "badge-danger" : (m.expiry_key === "expiring_soon" ? "badge-warning" : "badge-success");

                let movHtml = "<p class='form-help'>No movement history for this item yet.</p>";
                if (movs.length > 0) {
                    movHtml = "<div class='list-stack'>" + movs.map(function (mv) {
                        return `<div class='list-item'>
                            <div class='list-item-main'>
                                <strong>${escapeHtml(mv.movement_type)} (${mv.previous_quantity} → ${mv.new_quantity})</strong>
                                <span>${escapeHtml(mv.notes || "Stock update")} · ${escapeHtml(mv.created_at)}</span>
                            </div>
                        </div>`;
                    }).join("") + "</div>";
                }

                drawerBody.innerHTML = `
                    <div style="display:flex; gap:8px; flex-wrap:wrap;">
                        <span class="badge ${stockBadgeCls}">${escapeHtml(m.stock_status)}</span>
                        <span class="badge ${expBadgeCls}">${escapeHtml(m.expiry_status)}${m.days_to_expiry !== null ? ` (${m.days_to_expiry}d)` : ""}</span>
                    </div>
                    <div class="detail-grid">
                        <div class="detail-cell"><small>Quantity</small><strong>${m.quantity} ${escapeHtml(m.unit || "Units")}</strong></div>
                        <div class="detail-cell"><small>Reorder Level</small><strong>${m.reorder_level} ${escapeHtml(m.unit || "Units")}</strong></div>
                        <div class="detail-cell"><small>Manufacturer</small><strong>${escapeHtml(m.manufacturer || "—")}</strong></div>
                        <div class="detail-cell"><small>Storage Location</small><strong>${escapeHtml(m.storage_location || "—")}</strong></div>
                        <div class="detail-cell"><small>Unit Price</small><strong>₹${Number(m.unit_price || 0).toFixed(2)}</strong></div>
                        <div class="detail-cell"><small>Total Value</small><strong>₹${Number(m.total_value || 0).toFixed(2)}</strong></div>
                        <div class="detail-cell"><small>Manufacturing Date</small><strong>${escapeHtml(m.manufacturing_date || "—")}</strong></div>
                        <div class="detail-cell"><small>Expiry Date</small><strong>${escapeHtml(m.expiry_date)}</strong></div>
                    </div>
                    <div>
                        <small style="display:block; font-size:11px; color:var(--text-muted); margin-bottom:4px;">Description / Storage Notes</small>
                        <p style="font-size:13px; color:var(--text-secondary);">${escapeHtml(m.description || "No additional notes recorded.")}</p>
                    </div>
                    <div>
                        <small style="display:block; font-size:11px; color:var(--text-muted); margin-bottom:8px;">Recent Stock Movements</small>
                        ${movHtml}
                    </div>
                `;
            } catch (err) {
                drawerTitle.textContent = "Unable to load details";
                drawerBody.innerHTML = "<p class='empty-state'>Could not retrieve medicine details.</p>";
            }
        });
    });
});
