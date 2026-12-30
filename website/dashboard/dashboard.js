let rawData = null;
let currentMode = "all"; // "all" | "sprint" | "cycle" | "block"
let currentTrend = "period"; // "period" | "cumulative"
let hoursGaugeChart = null;
let costGaugeChart = null;
let roleChart = null;
let memberChart = null;
let weekChart = null;

// Ordine fisso dei componenti del gruppo (per cognome)
const MEMBER_ORDER = [
    "Sara Ballardin",
    "Shuhui Chen",
    "Simone Giuliano",
    "Alvise Greggio",
    "Daniele Nuzzaci",
    "Federico Temporin",
    "Tommaso Zorzetto"
];

// Plugin Chart.js per disegnare la lancetta a tachimetro sul grafico a semicerchio
const gaugeNeedlePlugin = {
    id: "gaugeNeedle",
    afterDatasetDraw(chart) {
        const cfg = chart.config.options.plugins && chart.config.options.plugins.gaugeNeedle;
        if (!cfg || typeof cfg.percentage !== "number") return;

        const meta = chart.getDatasetMeta(0);
        if (!meta || !meta.data || !meta.data.length) return;

        const arc = meta.data[0];
        const cx = arc.x;
        const cy = arc.y;
        const outerRadius = arc.outerRadius;
        const innerRadius = arc.innerRadius;

        const clamped = Math.max(0, Math.min(100, cfg.percentage));
        const angle = Math.PI + (clamped / 100) * Math.PI;
        const needleLen = innerRadius + (outerRadius - innerRadius) * 0.78;
        const baseWidth = 5;

        const { ctx } = chart;
        ctx.save();

        ctx.translate(cx, cy);
        ctx.rotate(angle);
        ctx.beginPath();
        ctx.moveTo(0, -baseWidth);
        ctx.lineTo(needleLen, 0);
        ctx.lineTo(0, baseWidth);
        ctx.closePath();
        ctx.fillStyle = "#1e293b";
        ctx.fill();

        ctx.beginPath();
        ctx.arc(0, 0, 7, 0, Math.PI * 2);
        ctx.fillStyle = "#1e293b";
        ctx.fill();
        ctx.beginPath();
        ctx.arc(0, 0, 3, 0, Math.PI * 2);
        ctx.fillStyle = "#ffffff";
        ctx.fill();

        ctx.restore();

        ctx.save();
        ctx.font = "600 11px system-ui, -apple-system, sans-serif";
        ctx.fillStyle = "#64748b";
        ctx.textAlign = "center";
        ctx.fillText("0%", cx - outerRadius + 10, cy + 14);
        ctx.fillText("100%", cx + outerRadius - 12, cy + 14);
        ctx.restore();
    }
};

const parseSprintNum = (sprintStr) => {
    if (typeof sprintStr === "number") return sprintStr;
    const match = sprintStr && String(sprintStr).match(/\d+/);
    return match ? parseInt(match[0], 10) : 0;
};

const getEntrySprintNum = (entry) => entry.sprint_number || parseSprintNum(entry.sprint);

const plannedHoursForWeek = (roleCfg, weekNum, projectWeeks = 20) => {
    if (!weekNum || weekNum < 1 || weekNum > projectWeeks) return 0;
    const blockIdx = Math.min(
        Math.floor((weekNum - 1) / 4),
        roleCfg.weekly_plan_by_block.length - 1
    );
    return roleCfg.weekly_plan_by_block[blockIdx];
};

const plannedHoursForWeeks = (roles, roleKeys, weeks, projectWeeks) =>
    weeks.reduce(
        (acc, wn) => acc + roleKeys.reduce((rSum, rk) => rSum + plannedHoursForWeek(roles[rk], wn, projectWeeks), 0),
        0
    );

const buildFallbackSprintSchedule = (validEntries, projectWeeks) => {
    const byNum = {};
    validEntries.forEach((e) => {
        const num = getEntrySprintNum(e);
        if (num < 1) return;
        if (!byNum[num]) {
            byNum[num] = {
                number: num,
                name: `Sprint ${num}`,
                start: e.sprint_start || null,
                durationDays: e.sprint_duration_days || null
            };
        }
    });

    const maxObs = Math.max(0, ...Object.keys(byNum).map(Number));
    const schedule = [];
    let lastWeek = 0;
    let num = 1;

    while (num <= maxObs || lastWeek < projectWeeks) {
        const obs = byNum[num];
        const span = obs && obs.durationDays
            ? Math.max(1, Math.round(obs.durationDays / 7))
            : num === 1
                ? 2
                : num === 2
                    ? 3
                    : 1;
        const weeks = Array.from({ length: span }, (_, idx) => lastWeek + idx + 1);
        lastWeek += span;
        schedule.push({
            number: num,
            name: `Sprint ${num}`,
            weeks,
            start: obs ? obs.start : null,
            end: null,
            role_cycle: null
        });
        num += 1;
    }

    const sprintsPerCycle = Math.max(1, Number(rawData.budget.role_sprints_per_cycle) || 2);
    let cycleNum = 1;
    let sprintsInCycle = 0;
    schedule.forEach((sp) => {
        if (sp.number <= 2) {
            sp.role_cycle = sp.number;
            cycleNum = sp.number + 1;
            sprintsInCycle = 0;
            return;
        }
        sp.role_cycle = cycleNum;
        sprintsInCycle += 1;
        if (sprintsInCycle >= sprintsPerCycle) {
            cycleNum += 1;
            sprintsInCycle = 0;
        }
    });

    return schedule;
};

const getSprintSchedule = (validEntries) => {
    const projectWeeks = rawData.budget.project_weeks || 20;
    const configured = rawData.budget.sprints;
    if (Array.isArray(configured) && configured.length > 0) {
        return [...configured].sort((a, b) => a.number - b.number);
    }
    return buildFallbackSprintSchedule(validEntries, projectWeeks);
};

const buildRoleCycles = (schedule) => {
    const byCycle = {};
    schedule.forEach((sp) => {
        const cNum = sp.role_cycle || 1;
        if (!byCycle[cNum]) {
            byCycle[cNum] = { number: cNum, sprints: [], weeks: [] };
        }
        byCycle[cNum].sprints.push(sp);
        sp.weeks.forEach((w) => {
            if (!byCycle[cNum].weeks.includes(w)) byCycle[cNum].weeks.push(w);
        });
    });

    return Object.values(byCycle)
        .sort((a, b) => a.number - b.number)
        .map((c) => {
            c.weeks.sort((a, b) => a - b);
            const firstSp = c.sprints[0];
            const lastSp = c.sprints[c.sprints.length - 1];
            const sprintTxt = firstSp.number === lastSp.number
                ? `S${firstSp.number}`
                : `S${firstSp.number}–S${lastSp.number}`;
            const wkTxt = c.weeks.length === 1
                ? `Sett. ${c.weeks[0]}`
                : `Sett. ${c.weeks[0]}–${c.weeks[c.weeks.length - 1]}`;
            const customLabel = c.sprints.find((s) => s.role_cycle_label)?.role_cycle_label;
            return {
                ...c,
                label: customLabel || `Turno ${c.number}`,
                sprintRangeLabel: sprintTxt,
                weekRangeLabel: wkTxt,
                start: firstSp.start || null,
                end: lastSp.end || null
            };
        });
};

const blockWeekRange = (blockNum, projectWeeks) => {
    const start = (blockNum - 1) * 4 + 1;
    const end = Math.min(blockNum * 4, projectWeeks);
    return { start, end };
};

const weeksInRange = (start, end) =>
    Array.from({ length: Math.max(0, end - start + 1) }, (_, i) => start + i);

const blockWeightForSprint = (sprintObj, start, end) => {
    if (!sprintObj || !sprintObj.weeks || !sprintObj.weeks.length) return 0;
    const overlap = sprintObj.weeks.filter((w) => w >= start && w <= end).length;
    return overlap / sprintObj.weeks.length;
};

const formatDateShort = (isoStr) => {
    if (!isoStr) return "";
    const parts = isoStr.split("-");
    if (parts.length !== 3) return isoStr;
    return `${parts[2]}/${parts[1]}`;
};

const formatSprintDates = (sp) => {
    if (!sp || !sp.start) return "";
    const s = formatDateShort(sp.start);
    const e = sp.end ? formatDateShort(sp.end) : "";
    return e ? `${s}–${e}` : s;
};

const formatWeekSpan = (weeks) => {
    if (!weeks || !weeks.length) return "";
    return weeks.length === 1 ? "1 sett." : `${weeks.length} sett.`;
};

const orderedMembers = (membersObj, entries) => {
    const set = new Set([
        ...MEMBER_ORDER,
        ...Object.values(membersObj || {}),
        ...entries.map((e) => e.member_name)
    ]);
    return [...set].sort((a, b) => {
        const ia = MEMBER_ORDER.indexOf(a);
        const ib = MEMBER_ORDER.indexOf(b);
        if (ia !== -1 && ib !== -1) return ia - ib;
        if (ia !== -1) return -1;
        if (ib !== -1) return 1;
        return a.localeCompare(b, "it");
    });
};

const gaugeColorForPct = (pct) => {
    if (pct > 100) return "#dc2626";
    if (pct >= 85) return "#d97706";
    return "#5d3a9b";
};

const buildGauge = (canvasId, prevInstance, pct) => {
    if (prevInstance) prevInstance.destroy();
    const clamped = Math.max(0, Math.min(100, pct));
    const fillColor = gaugeColorForPct(pct);

    return new Chart(document.getElementById(canvasId), {
        type: "doughnut",
        data: {
            datasets: [
                {
                    data: [clamped, 100 - clamped],
                    backgroundColor: [fillColor, "#e2e8f0"],
                    borderWidth: 0
                }
            ]
        },
        options: {
            responsive: true,
            maintainAspectRatio: false,
            rotation: -90,
            circumference: 180,
            cutout: "70%",
            layout: { padding: { top: 6, bottom: 18, left: 10, right: 10 } },
            plugins: {
                legend: { display: false },
                tooltip: { enabled: false },
                gaugeNeedle: { percentage: pct }
            }
        },
        plugins: [gaugeNeedlePlugin]
    });
};

const getValidEntries = () => {
    const { roles, project_start_date: projectStart = "2026-11-09" } = rawData.budget;
    return rawData.entries.filter((e) => {
        if (!roles[e.role]) return false;
        if (getEntrySprintNum(e) < 1) return false;
        if (e.sprint_start && e.sprint_start < projectStart) return false;
        return true;
    });
};

const getStartedSprintNum = (schedule) => {
    const now = new Date();
    const pad = (n) => String(n).padStart(2, "0");
    const today = `${now.getFullYear()}-${pad(now.getMonth() + 1)}-${pad(now.getDate())}`;
    return Math.max(0, ...schedule.filter((sp) => sp.start && sp.start <= today).map((sp) => sp.number));
};

const populatePeriodSelect = () => {
    const wrap = document.getElementById("period-select-wrap");
    const labelEl = document.getElementById("period-select-label");
    const selectEl = document.getElementById("period-select");

    if (currentMode === "all") {
        wrap.hidden = true;
        selectEl.innerHTML = "";
        return;
    }

    wrap.hidden = false;
    const validEntries = getValidEntries();
    const schedule = getSprintSchedule(validEntries);
    const projectWeeks = rawData.budget.project_weeks || 20;
    const lastLoggedSprintNum = Math.max(0, ...validEntries.map(getEntrySprintNum));
    const lastVisibleSprintNum = Math.max(lastLoggedSprintNum, getStartedSprintNum(schedule));

    if (currentMode === "sprint") {
        labelEl.textContent = "Sprint";
        const activeNums = new Set(validEntries.map(getEntrySprintNum));
        const visibleSprints = schedule.filter(
            (sp) => activeNums.has(sp.number) || sp.number <= lastVisibleSprintNum
        );
        const list = visibleSprints.length ? visibleSprints : schedule.slice(0, 1);

        selectEl.innerHTML = list.map((sp) => {
            const dates = formatSprintDates(sp);
            const span = formatWeekSpan(sp.weeks);
            const meta = dates ? `${span} · ${dates}` : span;
            return `<option value="${sp.number}">${sp.name} (${meta})</option>`;
        }).join("");
        selectEl.value = String(
            lastLoggedSprintNum > 0 ? lastLoggedSprintNum : list[list.length - 1].number
        );
        return;
    }

    if (currentMode === "cycle") {
        labelEl.textContent = "Turno ruoli";
        const cycles = buildRoleCycles(schedule);
        const activeCycles = cycles.filter((c) =>
            c.sprints.some((sp) => sp.number <= Math.max(1, lastVisibleSprintNum))
        );
        const list = activeCycles.length ? activeCycles : cycles;

        selectEl.innerHTML = list.map((c) => (
            `<option value="${c.number}">${c.label} (${c.sprintRangeLabel} · ${c.weekRangeLabel})</option>`
        )).join("");
        const currentCycle = cycles.find((c) =>
            c.sprints.some((sp) => sp.number === lastLoggedSprintNum)
        );
        selectEl.value = String(currentCycle ? currentCycle.number : list[list.length - 1].number);
        return;
    }

    if (currentMode === "block") {
        labelEl.textContent = "Blocco";
        const totalBlocks = Math.ceil(projectWeeks / 4);
        const lastSprintObj = schedule.find((sp) => sp.number === lastLoggedSprintNum);
        const lastLoggedWeek = lastSprintObj ? Math.max(...lastSprintObj.weeks) : 0;
        const activeBlock = lastLoggedWeek > 0
            ? Math.min(Math.ceil(lastLoggedWeek / 4), totalBlocks)
            : 1;

        selectEl.innerHTML = Array.from({ length: totalBlocks }, (_, idx) => {
            const bNum = idx + 1;
            const { start, end } = blockWeekRange(bNum, projectWeeks);
            return `<option value="${bNum}">Blocco ${bNum} (Sett. ${start}–${end})</option>`;
        }).join("");
        selectEl.value = String(activeBlock);
    }
};

const updateTrendButtons = () => {
    const periodLabelMap = {
        all: "Per Sprint",
        sprint: "Per Sprint",
        cycle: "Per Turno",
        block: "Per Blocco"
    };
    document.querySelectorAll(".trend-btn").forEach((btn) => {
        const isPeriod = btn.dataset.trend === "period";
        if (isPeriod) {
            btn.textContent = periodLabelMap[currentMode] || "Per Sprint";
        }
        const active = btn.dataset.trend === currentTrend;
        btn.classList.toggle("is-active", active);
        btn.setAttribute("aria-pressed", String(active));
    });
};

const formatSignedHoursPct = (diffHours, plannedHours) => {
    const sign = diffHours > 0 ? "+" : "";
    if (!plannedHours || plannedHours <= 0) {
        return `${sign}${diffHours.toFixed(1)} h`;
    }
    const pct = (diffHours / plannedHours) * 100;
    return `${sign}${diffHours.toFixed(1)} h (${sign}${pct.toFixed(1)}%)`;
};

const render = () => {
    const {
        roles,
        project_weeks: projectWeeks = 20,
        target_hours_per_member: targetMember = 88,
        max_hours_per_member: maxMember = 95,
        total_budget_eur: totalBudget
    } = rawData.budget;
    const roleKeys = Object.keys(roles);
    const validEntries = getValidEntries();
    const schedule = getSprintSchedule(validEntries);
    const sprintMap = Object.fromEntries(schedule.map((sp) => [sp.number, sp]));
    const cycles = buildRoleCycles(schedule);
    const selectVal = document.getElementById("period-select").value;

    const isFullProject = currentMode === "all";
    const selectedSprintNum = currentMode === "sprint" && selectVal ? parseInt(selectVal, 10) : null;
    const selectedCycleNum = currentMode === "cycle" && selectVal ? parseInt(selectVal, 10) : null;
    const selectedBlockNum = currentMode === "block" && selectVal ? parseInt(selectVal, 10) : null;

    const lastLoggedSprintNum = Math.max(0, ...validEntries.map(getEntrySprintNum));
    const activeSprintNums = [...new Set(validEntries.map(getEntrySprintNum))].sort((a, b) => a - b);

    let weightedEntries = [];
    let plannedWeeks = [];
    let periodDesc = `intero progetto (${projectWeeks} settimane)`;
    let hintText = "";

    if (isFullProject) {
        weightedEntries = validEntries.map((e) => ({ ...e, weight: 1 }));
        const latestSp = sprintMap[lastLoggedSprintNum];
        hintText = latestSp
            ? `Ultimo sprint attivo: ${latestSp.name} (${activeSprintNums.length} sprint rendicontati)`
            : "Nessuno sprint rendicontato";
    } else if (currentMode === "sprint" && selectedSprintNum) {
        const spObj = sprintMap[selectedSprintNum];
        weightedEntries = validEntries
            .filter((e) => getEntrySprintNum(e) === selectedSprintNum)
            .map((e) => ({ ...e, weight: 1 }));
        plannedWeeks = spObj ? spObj.weeks : [];
        periodDesc = spObj ? spObj.name : `Sprint ${selectedSprintNum}`;
        if (spObj) {
            const wkTxt = spObj.weeks.length === 1
                ? `Sett. ${spObj.weeks[0]}`
                : `Sett. ${spObj.weeks[0]}–${spObj.weeks[spObj.weeks.length - 1]}`;
            const dateTxt = formatSprintDates(spObj);
            hintText = dateTxt
                ? `Turno ${spObj.role_cycle} · ${formatWeekSpan(spObj.weeks)} (${wkTxt} · ${dateTxt})`
                : `Turno ${spObj.role_cycle} · ${formatWeekSpan(spObj.weeks)} (${wkTxt})`;
        }
    } else if (currentMode === "cycle" && selectedCycleNum) {
        const cycleObj = cycles.find((c) => c.number === selectedCycleNum);
        const cycleSprintNums = new Set(cycleObj ? cycleObj.sprints.map((s) => s.number) : []);
        weightedEntries = validEntries
            .filter((e) => cycleSprintNums.has(getEntrySprintNum(e)))
            .map((e) => ({ ...e, weight: 1 }));
        plannedWeeks = cycleObj ? cycleObj.weeks : [];
        periodDesc = cycleObj ? `${cycleObj.label} (${cycleObj.sprintRangeLabel})` : `Turno ${selectedCycleNum}`;
        if (cycleObj) {
            const dates = formatSprintDates(cycleObj);
            hintText = dates
                ? `Sprint inclusi: ${cycleObj.sprintRangeLabel} · ${cycleObj.weekRangeLabel} (${dates})`
                : `Sprint inclusi: ${cycleObj.sprintRangeLabel} · ${cycleObj.weekRangeLabel}`;
        }
    } else if (currentMode === "block" && selectedBlockNum) {
        const { start, end } = blockWeekRange(selectedBlockNum, projectWeeks);
        plannedWeeks = weeksInRange(start, end);
        periodDesc = `il Blocco ${selectedBlockNum} (Sett. ${start}–${end})`;

        let hasPartialSprint = false;
        const includedSprints = [];
        schedule.forEach((sp) => {
            const w = blockWeightForSprint(sp, start, end);
            if (w > 0) {
                if (w < 1) hasPartialSprint = true;
                includedSprints.push(w < 1 ? `${sp.name} (${Math.round(w * 100)}%)` : sp.name);
            }
        });

        weightedEntries = validEntries
            .map((e) => ({
                ...e,
                weight: blockWeightForSprint(sprintMap[getEntrySprintNum(e)], start, end)
            }))
            .filter((e) => e.weight > 0);

        hintText = includedSprints.length
            ? `Sprint nel blocco: ${includedSprints.join(", ")}${hasPartialSprint ? " · quota proporzionale su sprint a cavallo" : ""}`
            : `Settimane ${start}–${end}`;
    }

    document.getElementById("filter-sprint-info").textContent = hintText;

    // Preventivo per ruolo nel periodo scelto
    const plannedByRole = {};
    roleKeys.forEach((rk) => {
        plannedByRole[rk] = isFullProject
            ? roles[rk].total_hours
            : plannedWeeks.reduce((sum, wn) => sum + plannedHoursForWeek(roles[rk], wn, projectWeeks), 0);
    });

    // Consuntivo per ruolo
    const actualByRole = {};
    roleKeys.forEach((rk) => {
        actualByRole[rk] = 0;
    });
    weightedEntries.forEach((e) => {
        actualByRole[e.role] += e.hours * e.weight;
    });

    const totalPlannedHours = Object.values(plannedByRole).reduce((a, b) => a + b, 0);
    const totalActualHours = weightedEntries.reduce((a, e) => a + e.hours * e.weight, 0);
    const totalActualCost = roleKeys.reduce((acc, rk) => acc + actualByRole[rk] * roles[rk].hourly_rate, 0);
    const periodBudgetEur = isFullProject
        ? totalBudget
        : roleKeys.reduce((acc, rk) => acc + plannedByRole[rk] * roles[rk].hourly_rate, 0);

    const hoursPct = totalPlannedHours > 0 ? (totalActualHours / totalPlannedHours) * 100 : 0;
    const costPct = periodBudgetEur > 0 ? (totalActualCost / periodBudgetEur) * 100 : 0;

    // 1. Tachimetri Ore e Budget
    hoursGaugeChart = buildGauge("hoursGauge", hoursGaugeChart, hoursPct);
    const hoursPctEl = document.getElementById("gauge-hours-pct");
    hoursPctEl.textContent = `${hoursPct.toFixed(1)}%`;
    hoursPctEl.style.color = gaugeColorForPct(hoursPct);
    document.getElementById("gauge-hours-sub").textContent =
        `${totalActualHours.toFixed(1)} h fatte su ${totalPlannedHours.toFixed(0)} h preventivate`;

    costGaugeChart = buildGauge("costGauge", costGaugeChart, costPct);
    const costPctEl = document.getElementById("gauge-cost-pct");
    costPctEl.textContent = `${costPct.toFixed(1)}%`;
    costPctEl.style.color = gaugeColorForPct(costPct);
    document.getElementById("gauge-cost-sub").textContent =
        `€ ${totalActualCost.toFixed(0)} spesi su € ${periodBudgetEur.toFixed(0)} preventivati`;

    // 2. Scheda Ritmo Medio e Scostamento dal Preventivo Maturato
    const allMembers = orderedMembers(rawData.members, validEntries);
    const memberCount = allMembers.length || 7;
    const remainingHours = totalPlannedHours - totalActualHours;

    let equivalentWeeks = 0;
    let avgPlannedEquivalent = 0;
    let paceSubText = "Nessuno sprint rendicontato nel periodo";

    if (isFullProject) {
        const activeSprints = schedule.filter((sp) => activeSprintNums.includes(sp.number));
        const activeWeeks = activeSprints.flatMap((sp) => sp.weeks);
        equivalentWeeks = activeWeeks.length;
        const plannedActiveTotal = plannedHoursForWeeks(roles, roleKeys, activeWeeks, projectWeeks);
        avgPlannedEquivalent = equivalentWeeks > 0 ? plannedActiveTotal / equivalentWeeks : 0;
        if (equivalentWeeks > 0) {
            paceSubText = `Su ${activeSprints.length} sprint attivi (${equivalentWeeks} sett. equiv. · prev. medio: ${avgPlannedEquivalent.toFixed(1)} h/sett)`;
        }
    } else {
        equivalentWeeks = plannedWeeks.length;
        avgPlannedEquivalent = equivalentWeeks > 0 ? totalPlannedHours / equivalentWeeks : 0;
        if (equivalentWeeks > 0) {
            paceSubText = `Su ${equivalentWeeks} ${equivalentWeeks === 1 ? "settimana" : "settimane"} di piano (prev. medio: ${avgPlannedEquivalent.toFixed(1)} h/sett)`;
        }
    }

    const avgWeeklyHours = equivalentWeeks > 0 ? totalActualHours / equivalentWeeks : 0;
    document.getElementById("kpi-pace-label").textContent = isFullProject
        ? "Ritmo medio equivalente"
        : "Ritmo medio nel periodo";
    document.getElementById("kpi-weekly-avg").textContent = `${avgWeeklyHours.toFixed(1)} h/sett`;
    document.getElementById("kpi-weekly-sub").textContent = paceSubText;
    const periodMemberAvgPlanned = memberCount > 0 ? totalPlannedHours / memberCount : 0;
    document.getElementById("kpi-member-avg").textContent = `${(totalActualHours / memberCount).toFixed(1)} h`;
    const memberTargetLabelEl = document.getElementById("kpi-member-target-label");
    if (memberTargetLabelEl) {
        memberTargetLabelEl.textContent = isFullProject
            ? "Target / Max individuale"
            : "Media prevista / membro";
    }
    document.getElementById("kpi-member-target").textContent = isFullProject
        ? `${targetMember} h / ${maxMember} h`
        : `${periodMemberAvgPlanned.toFixed(1)} h`;
    document.getElementById("kpi-hours-remaining").textContent = `${remainingHours.toFixed(1)} h`;

    const varianceLabelEl = document.getElementById("kpi-variance-label");
    const varianceEl = document.getElementById("kpi-variance");
    if (isFullProject) {
        const maturedWeeks = schedule
            .filter((sp) => sp.number <= lastLoggedSprintNum)
            .flatMap((sp) => sp.weeks);
        const maturedPlanned = plannedHoursForWeeks(roles, roleKeys, maturedWeeks, projectWeeks);
        const diff = totalActualHours - maturedPlanned;
        varianceLabelEl.textContent = lastLoggedSprintNum > 0
            ? `Scostamento maturato (S1–S${lastLoggedSprintNum})`
            : "Scostamento sul maturato";
        varianceEl.textContent = maturedPlanned > 0 ? formatSignedHoursPct(diff, maturedPlanned) : "—";
        const absPct = maturedPlanned > 0 ? Math.abs((diff / maturedPlanned) * 100) : 0;
        varianceEl.style.color = diff > 0 && absPct > 10 ? "#dc2626" : absPct > 10 ? "#d97706" : "";
    } else {
        const diff = totalActualHours - totalPlannedHours;
        varianceLabelEl.textContent = "Scostamento periodo";
        varianceEl.textContent = totalPlannedHours > 0 ? formatSignedHoursPct(diff, totalPlannedHours) : "—";
        const absPct = totalPlannedHours > 0 ? Math.abs((diff / totalPlannedHours) * 100) : 0;
        varianceEl.style.color = diff > 0 && absPct > 10 ? "#dc2626" : absPct > 10 ? "#d97706" : "";
    }

    // 3. Grafico Preventivo vs Consuntivo per Ruolo
    document.getElementById("role-chart-desc").textContent = `Confronto ore per ${periodDesc}`;

    if (roleChart) roleChart.destroy();
    roleChart = new Chart(document.getElementById("roleChart"), {
        type: "bar",
        data: {
            labels: roleKeys.map((rk) => roles[rk].label),
            datasets: [
                {
                    label: "Preventivo (h)",
                    data: roleKeys.map((rk) => Number(plannedByRole[rk].toFixed(2))),
                    backgroundColor: "rgba(93, 58, 155, 0.22)",
                    borderColor: "#5d3a9b",
                    borderWidth: 1.5
                },
                {
                    label: "Consuntivo (h)",
                    data: roleKeys.map((rk) => Number(actualByRole[rk].toFixed(2))),
                    backgroundColor: "#5d3a9b"
                }
            ]
        },
        options: { responsive: true, maintainAspectRatio: false, scales: { y: { beginAtZero: true } } }
    });

    // 4. Grafico Carico per Singolo Membro
    const memberTotals = allMembers.map((m) =>
        Number(
            weightedEntries
                .filter((e) => e.member_name === m)
                .reduce((s, e) => s + e.hours * e.weight, 0)
                .toFixed(2)
        )
    );

    const memberBarColors = memberTotals.map((h) => {
        if (!isFullProject) return "#5d3a9b";
        if (h > maxMember) return "#dc2626";
        if (h > targetMember) return "#d97706";
        return "#5d3a9b";
    });

    document.getElementById("member-chart-desc").textContent = isFullProject
        ? `Ore totali per persona rispetto al target (${targetMember} h) e al limite massimo (${maxMember} h)`
        : `Ore svolte da ciascun componente in ${periodDesc} (media prevista di gruppo: ${periodMemberAvgPlanned.toFixed(1)} h/membro)`;

    const memberDatasets = [
        {
            type: "bar",
            label: "Ore svolte (h)",
            data: memberTotals,
            backgroundColor: memberBarColors,
            order: 2
        }
    ];

    if (isFullProject) {
        memberDatasets.push(
            {
                type: "line",
                label: `Target (${targetMember} h)`,
                data: allMembers.map(() => targetMember),
                borderColor: "#d97706",
                backgroundColor: "#d97706",
                borderDash: [6, 4],
                borderWidth: 2,
                pointRadius: 0,
                pointHoverRadius: 0,
                pointHitRadius: 0,
                order: 1
            },
            {
                type: "line",
                label: `Limite max (${maxMember} h)`,
                data: allMembers.map(() => maxMember),
                borderColor: "#dc2626",
                backgroundColor: "#dc2626",
                borderWidth: 2,
                pointRadius: 0,
                pointHoverRadius: 0,
                pointHitRadius: 0,
                order: 1
            }
        );
    } else if (periodMemberAvgPlanned > 0) {
        memberDatasets.push({
            type: "line",
            label: `Media prevista/membro (${periodMemberAvgPlanned.toFixed(1)} h)`,
            data: allMembers.map(() => Number(periodMemberAvgPlanned.toFixed(2))),
            borderColor: "#d97706",
            backgroundColor: "#d97706",
            borderDash: [6, 4],
            borderWidth: 2,
            pointRadius: 0,
            pointHoverRadius: 0,
            pointHitRadius: 0,
            order: 1
        });
    }

    if (memberChart) memberChart.destroy();
    memberChart = new Chart(document.getElementById("memberChart"), {
        type: "bar",
        data: { labels: allMembers, datasets: memberDatasets },
        options: {
            responsive: true,
            maintainAspectRatio: false,
            scales: {
                y: {
                    beginAtZero: true,
                    suggestedMax: isFullProject ? Math.max(100, maxMember + 5) : undefined
                }
            }
        }
    });

    // 5. Grafico Andamento Temporale (Per Sprint/Turno/Blocco o Cumulativo)
    updateTrendButtons();
    const trendTitleEl = document.getElementById("trend-chart-title");
    const trendDescEl = document.getElementById("trend-chart-desc");

    let trendLabels = [];
    let trendActuals = [];
    let trendPlans = [];
    let trendColors = [];
    let planSeriesLabel = "Preventivo (h)";
    let periodNoun = "Sprint";

    if (currentMode === "block") {
        periodNoun = "Blocco";
        planSeriesLabel = "Preventivo blocco (h)";
        const totalBlocks = Math.ceil(projectWeeks / 4);
        const lastSprintObj = sprintMap[lastLoggedSprintNum];
        const lastLoggedWeek = lastSprintObj ? Math.max(...lastSprintObj.weeks) : 0;

        for (let b = 1; b <= totalBlocks; b += 1) {
            const { start, end } = blockWeekRange(b, projectWeeks);
            trendLabels.push([`Blocco ${b}`, `Sett. ${start}–${end}`]);
            trendPlans.push(plannedHoursForWeeks(roles, roleKeys, weeksInRange(start, end), projectWeeks));

            if (start > lastLoggedWeek) {
                trendActuals.push(null);
            } else {
                const actual = validEntries.reduce(
                    (sum, e) => sum + e.hours * blockWeightForSprint(sprintMap[getEntrySprintNum(e)], start, end),
                    0
                );
                trendActuals.push(Number(actual.toFixed(2)));
            }
            trendColors.push(b === selectedBlockNum ? "#2e1065" : "rgba(93, 58, 155, 0.3)");
        }
    } else if (currentMode === "cycle") {
        periodNoun = "Turno ruoli";
        planSeriesLabel = "Preventivo turno (h)";
        cycles.forEach((c) => {
            trendLabels.push([c.label, c.sprintRangeLabel]);
            trendPlans.push(plannedHoursForWeeks(roles, roleKeys, c.weeks, projectWeeks));
            const minSprintInCycle = Math.min(...c.sprints.map((s) => s.number));
            if (minSprintInCycle > lastLoggedSprintNum) {
                trendActuals.push(null);
            } else {
                const cycleNums = new Set(c.sprints.map((s) => s.number));
                const actual = validEntries
                    .filter((e) => cycleNums.has(getEntrySprintNum(e)))
                    .reduce((s, e) => s + e.hours, 0);
                trendActuals.push(Number(actual.toFixed(2)));
            }
            trendColors.push(c.number === selectedCycleNum ? "#2e1065" : "rgba(93, 58, 155, 0.3)");
        });
    } else {
        periodNoun = "Sprint";
        planSeriesLabel = "Preventivo sprint (h)";
        schedule.forEach((sp) => {
            trendLabels.push([`S${sp.number}`, formatWeekSpan(sp.weeks)]);
            trendPlans.push(plannedHoursForWeeks(roles, roleKeys, sp.weeks, projectWeeks));
            if (sp.number > lastLoggedSprintNum) {
                trendActuals.push(null);
            } else {
                const actual = validEntries
                    .filter((e) => getEntrySprintNum(e) === sp.number)
                    .reduce((s, e) => s + e.hours, 0);
                trendActuals.push(Number(actual.toFixed(2)));
            }
            trendColors.push(
                isFullProject
                    ? "#5d3a9b"
                    : sp.number === selectedSprintNum
                        ? "#2e1065"
                        : "rgba(93, 58, 155, 0.3)"
            );
        });
    }

    let chartDatasets;
    if (currentTrend === "cumulative") {
        trendTitleEl.textContent = `Andamento cumulativo per ${periodNoun} (Ore reali vs Preventivo)`;
        trendDescEl.textContent = "Confronto progressivo tra ore accumulate fino allo sprint corrente e traiettoria del preventivo totale";

        let runPlan = 0;
        const cumPlans = trendPlans.map((p) => {
            runPlan += p;
            return Number(runPlan.toFixed(2));
        });

        let runActual = 0;
        const cumActuals = trendActuals.map((a) => {
            if (a === null) return null;
            runActual += a;
            return Number(runActual.toFixed(2));
        });

        chartDatasets = [
            {
                type: "line",
                label: "Preventivo cumulativo (h)",
                data: cumPlans,
                borderColor: "#dc2626",
                backgroundColor: "#dc2626",
                borderDash: [6, 4],
                borderWidth: 2,
                tension: 0.15,
                pointRadius: 3,
                order: 1
            },
            {
                type: "line",
                label: "Ore reali cumulative (h)",
                data: cumActuals,
                borderColor: "#5d3a9b",
                backgroundColor: "rgba(93, 58, 155, 0.12)",
                fill: true,
                borderWidth: 2.5,
                tension: 0.15,
                pointRadius: 4,
                spanGaps: false,
                order: 2
            }
        ];
    } else {
        trendTitleEl.textContent = `Consuntivo vs Preventivo per ${periodNoun}`;
        trendDescEl.textContent = currentMode === "block"
            ? "Confronto sui 5 blocchi da 4 settimane rispetto alle ore rendicontate"
            : currentMode === "cycle"
                ? "Confronto sui turni di rotazione ruoli rispetto alle ore rendicontate"
                : "Andamento su tutti gli sprint pianificati (considerando la durata effettiva di ciascuno sprint)";

        chartDatasets = [
            {
                type: "line",
                label: planSeriesLabel,
                data: trendPlans,
                borderColor: "#dc2626",
                backgroundColor: "#dc2626",
                borderDash: [6, 4],
                borderWidth: 2,
                tension: 0.15,
                order: 1
            },
            {
                type: "bar",
                label: "Ore rendicontate (h)",
                data: trendActuals,
                backgroundColor: trendColors,
                order: 2
            }
        ];
    }

    if (weekChart) weekChart.destroy();
    weekChart = new Chart(document.getElementById("weekChart"), {
        type: currentTrend === "cumulative" ? "line" : "bar",
        data: { labels: trendLabels, datasets: chartDatasets },
        options: { responsive: true, maintainAspectRatio: false, scales: { y: { beginAtZero: true } } }
    });

    // 6. Tabella Matrice Persona x Ruolo + Costo Effettivo Individuale
    document.getElementById("member-table-head").innerHTML = `
        <tr>
            <th>Membro</th>
            ${roleKeys.map((rk) => `<th class="num">${roles[rk].label}<small>€ ${roles[rk].hourly_rate}/h</small></th>`).join("")}
            <th class="num">Totale Ore</th>
            <th class="num">Costo Effettivo</th>
        </tr>
    `;

    document.getElementById("member-table-body").innerHTML = allMembers.map((member) => {
        let memberHours = 0;
        let memberCost = 0;

        const roleCells = roleKeys.map((rk) => {
            const h = weightedEntries
                .filter((e) => e.member_name === member && e.role === rk)
                .reduce((s, e) => s + e.hours * e.weight, 0);
            memberHours += h;
            memberCost += h * roles[rk].hourly_rate;
            return h > 0
                ? `<td class="num">${h.toFixed(1)} h</td>`
                : `<td class="num muted-zero">—</td>`;
        }).join("");

        return `
            <tr>
                <td><strong>${member}</strong></td>
                ${roleCells}
                <td class="num"><strong>${memberHours.toFixed(1)} h</strong></td>
                <td class="num"><strong>€ ${memberCost.toFixed(2)}</strong></td>
            </tr>
        `;
    }).join("");

    document.getElementById("member-table-foot").innerHTML = `
        <tr>
            <td>Totale Gruppo</td>
            ${roleKeys.map((rk) => `<td class="num">${actualByRole[rk].toFixed(1)} h</td>`).join("")}
            <td class="num">${totalActualHours.toFixed(1)} h</td>
            <td class="num">€ ${totalActualCost.toFixed(2)}</td>
        </tr>
    `;

    // 7. Tabella Riepilogo Budget per Ruolo
    document.getElementById("role-table-body").innerHTML = roleKeys.map((rk) => {
        const cfg = roles[rk];
        const planned = plannedByRole[rk];
        const actual = actualByRole[rk];
        const remaining = planned - actual;
        const cost = actual * cfg.hourly_rate;

        return `
            <tr>
                <td><strong>${cfg.label}</strong></td>
                <td class="num">€ ${cfg.hourly_rate}</td>
                <td class="num">${planned.toFixed(1)}</td>
                <td class="num">${actual.toFixed(1)}</td>
                <td class="num">${remaining.toFixed(1)}</td>
                <td class="num">€ ${cost.toFixed(2)}</td>
            </tr>
        `;
    }).join("");

    document.getElementById("role-table-foot").innerHTML = `
        <tr>
            <td>Totale</td>
            <td class="num">—</td>
            <td class="num">${totalPlannedHours.toFixed(1)}</td>
            <td class="num">${totalActualHours.toFixed(1)}</td>
            <td class="num">${remainingHours.toFixed(1)}</td>
            <td class="num">€ ${totalActualCost.toFixed(2)}</td>
        </tr>
    `;
};

const setMode = (mode) => {
    currentMode = mode;
    document.querySelectorAll(".mode-btn").forEach((btn) => {
        const active = btn.dataset.mode === mode;
        btn.classList.toggle("is-active", active);
        btn.setAttribute("aria-pressed", String(active));
    });
    populatePeriodSelect();
    render();
};

const setTrend = (trend) => {
    currentTrend = trend;
    render();
};

const init = async () => {
    const resp = await fetch("./data.json");
    rawData = await resp.json();

    const dt = new Date(rawData.generated_at).toLocaleString("it-IT");
    document.getElementById("meta-info").textContent = `${rawData.project_title} · Aggiornato il ${dt}`;
    if (rawData.is_mock) {
        document.getElementById("mock-banner").hidden = false;
    }

    document.querySelectorAll(".mode-btn").forEach((btn) => {
        btn.addEventListener("click", () => setMode(btn.dataset.mode));
    });
    document.querySelectorAll(".trend-btn").forEach((btn) => {
        btn.addEventListener("click", () => setTrend(btn.dataset.trend));
    });
    document.getElementById("period-select").addEventListener("change", render);

    setMode("all");
};

document.addEventListener("DOMContentLoaded", () => {
    init().catch((err) => {
        document.getElementById("meta-info").textContent = `Errore caricamento data.json: ${err.message}`;
    });
});
