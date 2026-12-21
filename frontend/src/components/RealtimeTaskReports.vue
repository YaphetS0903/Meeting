<script setup lang="ts">
import { chineseError } from "../errorMessages";
import { computed, h, onBeforeUnmount, ref, watch } from "vue";
import {
  api,
  download,
  query,
  rate,
  isLowReportRate,
  run,
  state,
} from "../api";
import {
  authorizedReportDepartments,
  reportDepartmentOptions,
  reportDepartmentScope,
} from "../reportDepartments";
import PeopleSelect from "./PeopleSelect.vue";
import ReportRateMeter from "./ReportRateMeter.vue";
import PeriodFilter from "./PeriodFilter.vue";
import StatusTag from "./StatusTag.vue";

const access = ref<any>(null);
const data = ref<any>(null);
const range = ref<Record<string, string>>({});
const department = ref("");
const person = ref<string | null>(null);
const source = ref<"all" | "meeting" | "direct">("all");
const loaded = ref<Record<string, any> | null>(null);
const busy = ref(false);
const error = ref("");

const canViewOthers = computed(() =>
  ["all", "departments"].includes(access.value?.mode),
);
const departments = computed(() => access.value?.departments || []);
const departmentOptions = computed(() =>
  access.value?.mode === "all"
    ? reportDepartmentOptions(departments.value)
    : authorizedReportDepartments(
        departments.value,
        access.value?.department_ids || [],
        access.value?.root_department_ids || [],
      ),
);
const people = computed(() =>
  (access.value?.users || []).filter(
    (p: any) =>
      p.active &&
      (!department.value ||
        reportDepartmentScope(departments.value, department.value).has(
          p.department_id,
        )),
  ),
);

const summaryMetrics = computed(() => {
  if (!data.value) return null;
  if (canViewOthers.value) return data.value.summary;
  const selfRow = (data.value.groups || []).find(
    (row: any) => row.id === state.me?.id,
  );
  return selfRow || data.value.summary;
});

const statusBarSegments = computed(() => {
  const m = summaryMetrics.value;
  if (!m || !m.items) return [];
  const list = [
    { key: "已完成", label: "已完成", count: m.completed, color: "#10b981" },
    { key: "待验证", label: "待验证", count: m.pending_verify, color: "#f59e0b" },
    {
      key: "到期未验证",
      label: "到期未验证",
      count: m.overdue_unverified,
      color: "#dc2626",
    },
    { key: "未完成", label: "未完成", count: m.incomplete, color: "#ef4444" },
    { key: "未到期", label: "未到期", count: m.not_due, color: "#3b82f6" },
    { key: "不统计", label: "不统计", count: m.excluded, color: "#94a3b8" },
    { key: "已关闭", label: "已关闭", count: m.closed || 0, color: "#64748b" },
  ];
  return list
    .filter((item) => item.count > 0)
    .map((item) => ({
      ...item,
      pct: ((item.count / m.items) * 100).toFixed(1),
    }));
});

const fields = [
  { key: "items", label: "任务总数", status: "", width: 92 },
  { key: "assessed", label: "应完成数", status: "", width: 92 },
  { key: "completed", label: "已完成", status: "已完成", width: 82 },
  { key: "pending_verify", label: "待验证", status: "待验证", width: 82 },
  {
    key: "overdue_unverified",
    label: "到期未验证",
    status: "到期未验证",
    width: 102,
  },
  { key: "incomplete", label: "未完成", status: "未完成", width: 82 },
  { key: "not_due", label: "未到期", status: "未到期", width: 82 },
  { key: "excluded", label: "不统计", status: "不统计", width: 82 },
  { key: "closed", label: "已关闭", status: "已关闭", width: 82 },
];

let generation = 0;
let detailGeneration = 0;
const detailsVisible = ref(false);
const detailBusy = ref(false);
const detailError = ref("");
const detailPerson = ref<any>(null);
const detailStatus = ref("");
const detailRows = ref<any[]>([]);
const detailPage = ref(1);
const detailTotal = ref(0);

const detailTitle = computed(() => {
  const statusLabel = detailStatus.value ? `${detailStatus.value}任务明细` : "实时任务明细";
  return detailPerson.value ? `${detailPerson.value.label} · ${statusLabel}` : statusLabel;
});

async function load() {
  const ticket = ++generation;
  detailGeneration++;
  detailsVisible.value = false;
  busy.value = true;
  error.value = "";
  data.value = loaded.value = null;
  try {
    const rights = await api("/reports/access");
    if (ticket !== generation) return;
    access.value = rights;
    if (!departmentOptions.value.some((d: any) => d.id === department.value))
      department.value = "";
    if (!people.value.some((p: any) => p.id === person.value))
      person.value = null;
    const params = {
      ...range.value,
      department_id: department.value || undefined,
      person_id: person.value || undefined,
      source: source.value,
    };
    const result = await api("/reports/realtime?" + query(params));
    if (ticket !== generation) return;
    data.value = result;
    loaded.value = params;
  } catch (e: any) {
    if (ticket === generation)
      error.value = chineseError(e, "实时任务单统计加载失败");
  } finally {
    if (ticket === generation) busy.value = false;
  }
}

function changed(next: Record<string, string>) {
  range.value = next;
  void load();
}

function departmentChanged() {
  if (!people.value.some((p: any) => p.id === person.value))
    person.value = null;
  void load();
}

function exportExcel() {
  if (!loaded.value) return;
  return run(() =>
    download(
      "/reports/realtime/export?" + query(loaded.value!),
      "实时任务单统计.xlsx",
    ),
  );
}

async function loadDetails() {
  if (!loaded.value) return;
  const ticket = ++detailGeneration;
  detailBusy.value = true;
  detailError.value = "";
  try {
    const result = await api(
      "/reports/realtime?" +
        query({
          ...loaded.value,
          person_id: detailPerson.value?.id || loaded.value.person_id,
          status: detailStatus.value || undefined,
          details_only: true,
          offset: (detailPage.value - 1) * 10,
          limit: 10,
        }),
    );
    if (ticket !== detailGeneration) return;
    detailRows.value = result.details || [];
    detailTotal.value = result.details_total || 0;
  } catch (e: any) {
    if (ticket === detailGeneration)
      detailError.value = chineseError(e, "任务明细加载失败");
  } finally {
    if (ticket === detailGeneration) detailBusy.value = false;
  }
}

function openDetails(personRow: any | null, status = "") {
  detailPerson.value = personRow;
  detailStatus.value = status;
  detailTotal.value = 0;
  detailsVisible.value = true;
  if (detailPage.value === 1) void loadDetails();
  else detailPage.value = 1;
}

function tableSummary({ columns: tableColumns }: any) {
  return tableColumns.map((column: any, index: number) => {
    if (!index) return "合计（按人）";
    const key = column.property;
    const value = data.value?.summary?.[key];
    if (key === "rate") {
      return h(
        "strong",
        { class: { "report-rate-low": isLowReportRate(value) } },
        rate(value),
      );
    }
    if (key === "overdue_unverified" && value > 0) {
      return h("strong", { class: "rt-danger-num" }, String(value));
    }
    return value ?? "";
  });
}

watch(detailPage, loadDetails);
watch(detailsVisible, (visible) => {
  if (!visible) {
    detailGeneration++;
    detailBusy.value = false;
  }
});
onBeforeUnmount(() => {
  generation++;
  detailGeneration++;
});
</script>

<template>
  <section class="panel rt-results">
    <header class="panel-heading">
      <div>
        <h2>
          实时任务单统计
          <span v-if="data && canViewOthers" class="count">{{
            data.groups.length
          }}</span>
        </h2>
        <p class="rt-subtitle">
          按任务计划完成日期（截止日）实时统计，解决月末到期但次月开会验证的时间差盲区。
        </p>
      </div>
    </header>

    <div class="filters rt-filters">
      <div class="rt-period-row">
        <PeriodFilter @change="changed" />
        <el-radio-group
          v-model="source"
          size="small"
          class="rt-source-switch"
          @change="load"
        >
          <el-radio-button value="all">全部任务</el-radio-button>
          <el-radio-button value="meeting">仅会议任务</el-radio-button>
          <el-radio-button value="direct">仅直接派发</el-radio-button>
        </el-radio-group>
        <el-button
          v-if="loaded && access?.can_export"
          class="rt-export"
          @click="exportExcel"
          >导出 Excel</el-button
        >
      </div>

      <div v-if="canViewOthers" class="rt-scope-row">
        <label class="filter-field">
          <span>部门</span>
          <el-select
            v-model="department"
            clearable
            filterable
            :placeholder="access?.mode === 'all' ? '全部部门' : '全部授权部门'"
            @change="departmentChanged"
          >
            <el-option
              v-for="d in departmentOptions"
              :key="d.id"
              :label="d.label"
              :value="d.id"
            />
          </el-select>
        </label>
        <label class="filter-field">
          <span>人员</span>
          <PeopleSelect
            v-model="person"
            :users="people"
            search-only
            placeholder="全部人员"
            @update:model-value="load"
          />
        </label>
      </div>
    </div>

    <el-alert
      v-if="error"
      type="error"
      :title="error"
      show-icon
      :closable="false"
    />

    <div v-if="busy && !data" class="rt-loading" v-loading="true" />

    <template v-else-if="data && summaryMetrics">
      <div class="rt-kpi-grid">
        <div
          class="rt-kpi-card is-hero"
          :class="{ 'is-low': isLowReportRate(summaryMetrics.rate) }"
        >
          <div class="rt-kpi-label">实时完成率</div>
          <div class="rt-kpi-rate">{{ rate(summaryMetrics.rate) }}</div>
          <div class="rt-kpi-desc">
            已完成 {{ summaryMetrics.completed }} / 应完成
            {{ summaryMetrics.assessed }}
          </div>
        </div>

        <button
          type="button"
          class="rt-kpi-card is-clickable"
          @click="openDetails(null, '')"
        >
          <div class="rt-kpi-label">任务总数</div>
          <div class="rt-kpi-num">{{ summaryMetrics.items }}</div>
          <div class="rt-kpi-desc">
            未到期 {{ summaryMetrics.not_due }} · 已关闭
            {{ summaryMetrics.closed || 0 }} · 不统计
            {{ summaryMetrics.excluded }}
          </div>
        </button>

        <button
          type="button"
          class="rt-kpi-card is-clickable is-success"
          @click="openDetails(null, '已完成')"
        >
          <div class="rt-kpi-label">已完成</div>
          <div class="rt-kpi-num">{{ summaryMetrics.completed }}</div>
          <div class="rt-kpi-desc">已验证通过或会议确认</div>
        </button>

        <button
          type="button"
          class="rt-kpi-card is-clickable is-danger"
          @click="openDetails(null, '到期未验证')"
        >
          <div class="rt-kpi-label">到期未验证</div>
          <div class="rt-kpi-num">{{ summaryMetrics.overdue_unverified }}</div>
          <div class="rt-kpi-desc">已过期且未交凭证（点击看明细）</div>
        </button>

        <button
          type="button"
          class="rt-kpi-card is-clickable is-warning"
          @click="openDetails(null, '待验证')"
        >
          <div class="rt-kpi-label">待验证（已交凭证）</div>
          <div class="rt-kpi-num">{{ summaryMetrics.pending_verify }}</div>
          <div class="rt-kpi-desc">员工已交凭证，待验证人审核</div>
        </button>
      </div>

      <div v-if="statusBarSegments.length" class="rt-bar-panel">
        <div class="rt-bar-title">
          实时任务状态分布（统计截至 {{ data.as_of }}）
        </div>
        <div class="rt-bar-track">
          <button
            v-for="seg in statusBarSegments"
            :key="seg.key"
            type="button"
            class="rt-bar-seg"
            :style="{ width: seg.pct + '%', background: seg.color }"
            :title="`${seg.label}：${seg.count} 条（${seg.pct}%），点击查看明细`"
            @click="openDetails(null, seg.key)"
          >
            <span v-if="Number(seg.pct) >= 8">{{ seg.pct }}%</span>
          </button>
        </div>
        <div class="rt-bar-legend">
          <button
            v-for="seg in statusBarSegments"
            :key="seg.key"
            type="button"
            class="rt-legend-item"
            @click="openDetails(null, seg.key)"
          >
            <span class="rt-dot" :style="{ background: seg.color }" />
            <span>{{ seg.label }} {{ seg.count }}</span>
          </button>
        </div>
      </div>

      <el-table
        v-loading="busy"
        :data="data.groups"
        stripe
        border
        :show-summary="data.groups.length > 1"
        :summary-method="tableSummary"
        empty-text="该周期内暂无符合条件的任务单"
      >
        <el-table-column prop="label" label="姓名" min-width="120" fixed>
          <template #default="{ row }">
            <span>{{ row.label }}</span>
            <span v-if="!row.active" class="muted small">（已停用）</span>
          </template>
        </el-table-column>

        <el-table-column
          v-for="f in fields"
          :key="f.key"
          :prop="f.key"
          :label="f.label"
          :min-width="f.width"
          align="right"
        >
          <template #default="{ row }">
            <button
              v-if="row[f.key] > 0 && f.key !== 'assessed'"
              type="button"
              class="rt-cell-link"
              :class="{
                'is-danger': f.key === 'overdue_unverified',
                'is-warning': f.key === 'pending_verify',
              }"
              @click="openDetails(row, f.status)"
            >
              {{ row[f.key] }}
            </button>
            <span v-else>{{ row[f.key] }}</span>
          </template>
        </el-table-column>

        <el-table-column prop="rate" label="实时完成率" min-width="150">
          <template #default="{ row }">
            <ReportRateMeter :value="row.rate" />
          </template>
        </el-table-column>
      </el-table>

      <p class="rt-footnote">
        口径说明：按任务单计划完成日期（<code>due_date</code>）归集所选周期；实时完成率 = 已完成 ÷（已完成 + 待验证 + 到期未验证 + 未完成），未到期与不统计不计入分母。
        <span v-if="data.undated_count > 0">
          另有 {{ data.undated_count }} 条未设置计划完成日期的任务未计入周期统计。
        </span>
      </p>
    </template>

    <el-dialog
      v-model="detailsVisible"
      :title="detailTitle"
      width="min(980px, 94vw)"
      destroy-on-close
    >
      <el-alert
        v-if="detailError"
        type="error"
        :title="detailError"
        show-icon
        :closable="false"
      />
      <el-table
        v-loading="detailBusy"
        :data="detailRows"
        stripe
        border
        empty-text="暂无任务明细"
      >
        <el-table-column prop="content" label="任务内容" min-width="220" />
        <el-table-column prop="source_label" label="任务来源" min-width="150" />
        <el-table-column prop="owner_name" label="责任人" width="90" />
        <el-table-column prop="verifier_name" label="验证人" width="90" />
        <el-table-column prop="due_date" label="计划完成日期" width="118">
          <template #default="{ row }">
            <span
              :class="{
                'rt-danger-num':
                  row.status === '到期未验证' || row.status === '未完成',
              }"
              >{{ row.due_date || "—" }}</span
            >
            <span v-if="row.overdue_days > 0" class="rt-overdue-pill"
              >超期{{ row.overdue_days }}天</span
            >
          </template>
        </el-table-column>
        <el-table-column prop="status" label="实时状态" width="112">
          <template #default="{ row }">
            <StatusTag :value="row.status" />
          </template>
        </el-table-column>
        <el-table-column label="凭证说明" min-width="140">
          <template #default="{ row }">
            <span v-if="row.has_pending_evidence" class="rt-evidence-text">
              {{ row.evidence_explanation || "已提交凭证，待验证" }}
            </span>
            <span v-else class="muted">—</span>
          </template>
        </el-table-column>
      </el-table>
      <div v-if="detailTotal > 10" class="rt-pagination">
        <el-pagination
          v-model:current-page="detailPage"
          :page-size="10"
          :total="detailTotal"
          layout="total, prev, pager, next"
          background
        />
      </div>
    </el-dialog>
  </section>
</template>

<style scoped>
.rt-subtitle {
  margin: 4px 0 0;
  font-size: 13px;
  color: #64748b;
}
.rt-filters {
  display: flex;
  flex-direction: column;
  gap: 12px;
  margin-bottom: 16px;
}
.rt-period-row {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 12px;
}
.rt-export {
  margin-left: auto;
}
.rt-scope-row {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(220px, 1fr));
  gap: 12px;
}
.rt-loading {
  min-height: 180px;
}
.rt-kpi-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(175px, 1fr));
  gap: 12px;
  margin-bottom: 16px;
}
.rt-kpi-card {
  text-align: left;
  padding: 16px 18px;
  border-radius: 12px;
  background: #fff;
  border: 1px solid #e2e8f0;
  display: flex;
  flex-direction: column;
  gap: 6px;
}
.rt-kpi-card.is-clickable {
  cursor: pointer;
  transition: border-color 0.15s, box-shadow 0.15s, transform 0.15s;
}
.rt-kpi-card.is-clickable:hover {
  border-color: #93c5fd;
  box-shadow: 0 4px 12px rgba(37, 99, 235, 0.08);
  transform: translateY(-1px);
}
.rt-kpi-card.is-hero {
  background: linear-gradient(135deg, #1d4ed8, #2563eb);
  border-color: transparent;
  color: #fff;
}
.rt-kpi-card.is-hero.is-low {
  background: linear-gradient(135deg, #991b1b, #b91c1c);
}
.rt-kpi-card.is-hero .rt-kpi-label,
.rt-kpi-card.is-hero .rt-kpi-desc {
  color: rgba(255, 255, 255, 0.85);
}
.rt-kpi-card.is-danger {
  border-color: #fecaca;
  background: #fef2f2;
}
.rt-kpi-card.is-danger .rt-kpi-num {
  color: #dc2626;
}
.rt-kpi-card.is-warning {
  border-color: #fde68a;
  background: #fffbeb;
}
.rt-kpi-card.is-warning .rt-kpi-num {
  color: #d97706;
}
.rt-kpi-card.is-success .rt-kpi-num {
  color: #059669;
}
.rt-kpi-label {
  font-size: 13px;
  font-weight: 600;
  color: #475569;
}
.rt-kpi-rate,
.rt-kpi-num {
  font-size: 28px;
  font-weight: 700;
  line-height: 1.15;
  color: #0f172a;
}
.rt-kpi-card.is-hero .rt-kpi-rate {
  color: #fff;
}
.rt-kpi-desc {
  font-size: 12px;
  color: #64748b;
}
.rt-bar-panel {
  padding: 14px 16px;
  border-radius: 10px;
  border: 1px solid #e2e8f0;
  background: #fff;
  margin-bottom: 16px;
}
.rt-bar-title {
  font-size: 13px;
  font-weight: 600;
  color: #334155;
  margin-bottom: 10px;
}
.rt-bar-track {
  display: flex;
  height: 24px;
  border-radius: 6px;
  overflow: hidden;
  background: #f1f5f9;
}
.rt-bar-seg {
  border: none;
  padding: 0;
  color: #fff;
  font-size: 11px;
  font-weight: 600;
  cursor: pointer;
  display: flex;
  align-items: center;
  justify-content: center;
  transition: opacity 0.15s;
}
.rt-bar-seg:hover {
  opacity: 0.88;
}
.rt-bar-legend {
  display: flex;
  flex-wrap: wrap;
  gap: 14px;
  margin-top: 10px;
}
.rt-legend-item {
  border: none;
  background: none;
  padding: 0;
  cursor: pointer;
  display: inline-flex;
  align-items: center;
  gap: 6px;
  font-size: 12px;
  color: #475569;
}
.rt-legend-item:hover {
  color: #1d4ed8;
}
.rt-dot {
  width: 9px;
  height: 9px;
  border-radius: 2px;
}
.rt-cell-link {
  border: none;
  background: none;
  padding: 0;
  cursor: pointer;
  color: #2563eb;
  font-weight: 600;
  text-decoration: underline;
}
.rt-cell-link.is-danger,
.rt-danger-num {
  color: #dc2626;
  font-weight: 600;
}
.rt-cell-link.is-warning {
  color: #d97706;
}
.rt-overdue-pill {
  display: inline-block;
  margin-left: 4px;
  padding: 1px 5px;
  border-radius: 4px;
  background: #fee2e2;
  color: #b91c1c;
  font-size: 11px;
}
.rt-evidence-text {
  color: #b45309;
  font-size: 12px;
}
.rt-footnote {
  margin: 14px 0 0;
  font-size: 12px;
  color: #64748b;
  line-height: 1.6;
}
.rt-pagination {
  display: flex;
  justify-content: flex-end;
  margin-top: 14px;
}
</style>
