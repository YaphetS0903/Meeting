<script setup lang="ts">
import { computed, onMounted, ref, watch } from "vue";
import { useRoute, useRouter } from "vue-router";
import { api, isLowReportRate } from "../api";
import { chineseError } from "../errorMessages";
import "../reports-dashboard.css";

interface ReportDetailItem {
  record_id: string;
  source_type: "meeting" | "direct";
  source_label: string;
  meeting_id: string | null;
  meeting_title: string | null;
  meeting_date: string | null;
  task_id: string | null;
  task_code: string | null;
  content: string;
  due_date: string | null;
  status: string;
  assessment_basis: string;
  notes: string;
  date_history: string[];
}

interface ReportPayload {
  id: string;
  batch_id: string;
  user_id: string;
  user_name: string;
  push_date: string;
  report_kind: string;
  report_kind_label: string;
  title: string;
  period_label: string;
  period_start: string;
  period_end: string;
  cutoff_at: string;
  cutoff_text: string;
  cutoff_is_actual: boolean;
  total_count: number;
  completed_count: number;
  incomplete_count: number;
  not_due_count: number;
  excluded_count: number;
  closed_count: number;
  assessed_count: number;
  completion_rate: number | null;
  completion_rate_text: string;
  is_low_rate: boolean;
  details: ReportDetailItem[];
  siblings: { id: string; report_kind: string; label: string; period_label: string }[];
}

const route = useRoute();
const router = useRouter();

const loading = ref(true);
const errorMessage = ref("");
const report = ref<ReportPayload | null>(null);
const activeStatus = ref<string>("ALL");

const statusFilters = computed(() => {
  const r = report.value;
  if (!r) return [];
  return [
    { key: "ALL", label: "任务总数", count: r.total_count, tone: "total" },
    { key: "已完成", label: "已完成", count: r.completed_count, tone: "done" },
    { key: "未完成", label: "未完成", count: r.incomplete_count, tone: "overdue" },
    { key: "未到期", label: "未到期", count: r.not_due_count, tone: "pending" },
    { key: "不统计", label: "不统计", count: r.excluded_count, tone: "excluded" },
    { key: "已关闭", label: "已关闭", count: r.closed_count, tone: "closed" },
  ];
});

const filteredDetails = computed(() => {
  const rows = report.value?.details || [];
  if (activeStatus.value === "ALL") return rows;
  return rows.filter((item) => item.status === activeStatus.value);
});

const lowRate = computed(() => isLowReportRate(report.value?.completion_rate ?? null));

function statusTagType(status: string): "success" | "danger" | "primary" | "info" | "warning" {
  if (status === "已完成") return "success";
  if (status === "未完成") return "danger";
  if (status === "未到期") return "primary";
  return "info";
}

async function load() {
  const id = String(route.params.id || "").trim();
  if (!id) {
    errorMessage.value = "报表编号无效";
    loading.value = false;
    return;
  }
  loading.value = true;
  errorMessage.value = "";
  activeStatus.value = "ALL";
  try {
    report.value = await api(`/periodic-task-reports/${encodeURIComponent(id)}`);
  } catch (err: any) {
    report.value = null;
    errorMessage.value = chineseError(err, "加载个人任务报表失败，请稍后重试");
  } finally {
    loading.value = false;
  }
}

function selectStatus(key: string) {
  activeStatus.value = key;
}

function openTarget(item: ReportDetailItem) {
  if (item.task_id) {
    router.push({ path: "/tasks", query: { id: item.task_id } });
  } else if (item.meeting_id) {
    router.push(`/meetings/${item.meeting_id}`);
  }
}

function switchSibling(id: string) {
  if (id !== route.params.id) {
    router.replace(`/my-task-reports/${id}`);
  }
}

watch(() => route.params.id, () => void load());
onMounted(() => void load());
</script>

<template>
  <section class="page-stack periodic-report-page">
    <div v-if="loading" class="panel periodic-state-box">
      <el-skeleton :rows="5" animated />
      <p class="muted">正在加载任务报表明细…</p>
    </div>

    <div v-else-if="errorMessage" class="panel periodic-state-box">
      <el-result icon="error" title="无法查看报表" :sub-title="errorMessage">
        <template #extra>
          <el-button type="primary" @click="load">重新加载</el-button>
          <el-button @click="router.push('/tasks')">返回我的待办</el-button>
        </template>
      </el-result>
    </div>

    <template v-else-if="report">
      <header class="panel periodic-header">
        <div class="periodic-header-main">
          <div>
            <p class="eyebrow">历史推送快照 · {{ report.user_name }}</p>
            <h1>{{ report.title }}</h1>
            <div class="periodic-meta">
              <span><strong>统计区间：</strong>{{ report.period_label }}（{{ report.period_start }} 至 {{ report.period_end }}）</span>
              <span><strong>数据截点：</strong>{{ report.cutoff_text }}</span>
            </div>
          </div>
          <div class="periodic-rate-badge" :class="{ 'rate-below-target': lowRate }">
            <span>完成率</span>
            <strong>{{ report.completion_rate_text }}</strong>
            <small v-if="report.assessed_count > 0">
              已完成 {{ report.completed_count }} / 考核 {{ report.assessed_count }}
            </small>
            <small v-else>本期间无考核项</small>
          </div>
        </div>

        <div v-if="report.siblings.length > 1" class="periodic-siblings">
          <button
            v-for="sib in report.siblings"
            :key="sib.id"
            type="button"
            class="sibling-pill"
            :class="{ active: sib.id === report.id }"
            @click="switchSibling(sib.id)"
          >
            {{ sib.label }}（{{ sib.period_label }}）
          </button>
        </div>
      </header>

      <section class="periodic-filter-grid" aria-label="状态筛选">
        <button
          v-for="item in statusFilters"
          :key="item.key"
          type="button"
          class="periodic-stat-card"
          :data-tone="item.tone"
          :class="{ active: activeStatus === item.key }"
          @click="selectStatus(item.key)"
        >
          <span class="stat-label">{{ item.label }}</span>
          <strong class="stat-num">{{ item.count }}</strong>
        </button>
      </section>

      <section class="panel periodic-table-panel">
        <div class="periodic-table-head">
          <h2>
            任务单明细
            <small>
              （当前显示 {{ filteredDetails.length }} / 共 {{ report.total_count }} 条{{ activeStatus === "ALL" ? "" : ` · 筛选：${activeStatus}` }}）
            </small>
          </h2>
          <el-button v-if="activeStatus !== 'ALL'" text type="primary" @click="selectStatus('ALL')">
            恢复查看全部
          </el-button>
        </div>

        <el-empty v-if="report.total_count === 0" description="本期间暂无任务" />
        <el-empty
          v-else-if="filteredDetails.length === 0"
          :description="`「${activeStatus}」状态下暂无任务记录`"
        >
          <el-button type="primary" plain @click="selectStatus('ALL')">查看全部任务</el-button>
        </el-empty>

        <el-table v-else :data="filteredDetails" stripe border style="width: 100%">
          <el-table-column prop="task_code" label="任务单号" width="145">
            <template #default="{ row }">
              <span class="code-cell">{{ row.task_code || "—" }}</span>
            </template>
          </el-table-column>
          <el-table-column prop="content" label="任务内容" min-width="260">
            <template #default="{ row }">
              <div class="content-cell">{{ row.content }}</div>
              <div v-if="row.date_history?.length" class="sub-note">
                历史计划日期：{{ row.date_history.join(" → ") }}
              </div>
              <div v-if="row.notes" class="sub-note">说明：{{ row.notes }}</div>
            </template>
          </el-table-column>
          <el-table-column prop="due_date" label="计划完成日期" width="130">
            <template #default="{ row }">{{ row.due_date || "—" }}</template>
          </el-table-column>
          <el-table-column prop="status" label="统计状态" width="110">
            <template #default="{ row }">
              <el-tag :type="statusTagType(row.status)" effect="light">{{ row.status }}</el-tag>
            </template>
          </el-table-column>
          <el-table-column prop="source_label" label="任务来源 / 会议名称" min-width="180" />
          <el-table-column prop="assessment_basis" label="考核日期 / 依据" min-width="200" />
          <el-table-column label="操作" width="110" fixed="right">
            <template #default="{ row }">
              <el-button
                v-if="row.task_id || row.meeting_id"
                link
                type="primary"
                @click="openTarget(row)"
              >
                {{ row.task_id ? "查看任务单" : "查看会议" }}
              </el-button>
              <span v-else class="muted">—</span>
            </template>
          </el-table-column>
        </el-table>
      </section>
    </template>
  </section>
</template>

<style scoped>
.periodic-report-page { display: flex; flex-direction: column; gap: 16px; }
.periodic-state-box { padding: 28px; text-align: center; }
.periodic-header { padding: 20px 24px; }
.periodic-header-main { display: flex; justify-content: space-between; align-items: center; gap: 20px; flex-wrap: wrap; }
.periodic-header h1 { margin: 4px 0 8px; font-size: 22px; color: var(--ink, #122039); }
.periodic-meta { display: flex; flex-wrap: wrap; gap: 8px 24px; font-size: 13px; color: #475569; }
.periodic-rate-badge { min-width: 170px; padding: 14px 20px; border-radius: 10px; background: var(--el-color-primary, #245cba); color: #fff; text-align: right; }
.periodic-rate-badge.rate-below-target { background: #a51f37; }
.periodic-rate-badge span { display: block; font-size: 13px; opacity: 0.9; }
.periodic-rate-badge strong { display: block; margin: 4px 0; font-size: 28px; line-height: 1.1; font-variant-numeric: tabular-nums; }
.periodic-rate-badge small { font-size: 12px; opacity: 0.9; }
.periodic-siblings { display: flex; flex-wrap: wrap; gap: 8px; margin-top: 16px; padding-top: 14px; border-top: 1px solid var(--line, #e2e8f0); }
.sibling-pill { border: 1px solid #cbd5e1; background: #f8fafc; color: #334155; border-radius: 999px; padding: 6px 14px; font-size: 13px; cursor: pointer; }
.sibling-pill.active { background: #245cba; border-color: #245cba; color: #fff; font-weight: 600; }
.periodic-filter-grid { display: grid; grid-template-columns: repeat(6, minmax(0, 1fr)); gap: 12px; }
.periodic-stat-card { display: flex; flex-direction: column; align-items: flex-start; padding: 14px 16px; background: #fff; border: 1px solid var(--line, #d9e2ef); border-radius: 10px; cursor: pointer; transition: border-color 0.15s, box-shadow 0.15s; }
.periodic-stat-card:hover { border-color: #245cba; }
.periodic-stat-card.active { border-color: #245cba; box-shadow: 0 0 0 2px rgba(36, 92, 186, 0.16); background: #f0f6ff; }
.periodic-stat-card .stat-label { font-size: 13px; color: #475569; font-weight: 600; }
.periodic-stat-card .stat-num { margin-top: 6px; font-size: 26px; line-height: 1.1; font-variant-numeric: tabular-nums; color: #122039; }
.periodic-stat-card[data-tone="done"] .stat-num { color: #079e82; }
.periodic-stat-card[data-tone="overdue"] .stat-num { color: #b91c1c; }
.periodic-stat-card[data-tone="pending"] .stat-num { color: #245cba; }
.periodic-table-panel { padding: 18px 20px; }
.periodic-table-head { display: flex; justify-content: space-between; align-items: center; margin-bottom: 14px; }
.periodic-table-head h2 { margin: 0; font-size: 16px; color: #122039; }
.periodic-table-head h2 small { font-weight: 400; color: #64748b; font-size: 13px; }
.code-cell { font-family: ui-monospace, SFMono-Regular, Menlo, monospace; font-size: 12px; }
.content-cell { font-weight: 500; color: #0f172a; }
.sub-note { margin-top: 4px; font-size: 12px; color: #64748b; }
@media (max-width: 960px) { .periodic-filter-grid { grid-template-columns: repeat(3, minmax(0, 1fr)); } }
</style>
