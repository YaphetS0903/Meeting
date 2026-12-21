<script setup lang="ts">
import StatusTag from "./StatusTag.vue";
const props=defineProps<{rows:any[];draft:any;offset:number;actions:boolean;assess:boolean}>();
const emit=defineEmits<{remove:[row:any]}>();
function change(row:any, patch:any){
  if(!props.assess || row.stale) return;
  const reviews=(props.draft.direct_task_reviews ||= {});
  reviews[row.id]={task_version:row.task_version,original_status:row.status,request_id:row.request_id || null,...reviews[row.id],...patch};
  if(reviews[row.id].status==='已完成') reviews[row.id].postponed_due_date=null;
}
function reset(id:string){delete props.draft.direct_task_reviews[id];}
</script>
<template><tbody>
<tr v-for="(row,index) in rows" :key="row.id" class="direct-row">
<td>{{ offset+index+1 }}</td>
<td class="content-cell"><el-tag type="primary" size="small" effect="light">领导直派</el-tag> <span class="issuer">{{ row.issuer_name }} · {{ row.code }}</span><p>{{ row.content }}</p><p v-if="row.requirements">{{ row.requirements }}</p><p v-if="row.deliverable">输出物：{{ row.deliverable }}</p><strong v-if="row.stale" style="color:#b42318">任务或凭证有变化，请重置后重新核对。</strong></td>
<td>{{ row.owner_names?.join('、') || '—' }}</td>
<td><component :is="row.nextDate ? 's' : 'span'">{{ row.due_date || '—' }}</component>
<el-date-picker v-if="assess && !row.stale && !['已完成','待验证'].includes(row.status) && row.result !== '已完成'" :model-value="row.nextDate" @update:model-value="change(row,{postponed_due_date:$event || null})" type="date" value-format="YYYY-MM-DD" placeholder="延期至" :aria-label="`${row.code} 延期至`" style="width:100%;margin-top:6px"/><p v-else-if="row.nextDate">{{ row.nextDate }}</p></td>
<td><el-select v-if="assess && row.status!=='已完成' && !row.stale" :model-value="row.result" :aria-label="`${row.code} 完成结果`" @update:model-value="change(row,{status:$event})"><el-option v-for="s in row.status==='待验证' ? ['待验证','已完成'] : ['已完成','未完成','未到期']" :key="s" :label="s" :value="s" :disabled="s==='待验证'"/></el-select><StatusTag v-else :value="row.result"/></td>
<td><el-input v-if="assess && !row.stale" type="textarea" :autosize="{minRows:2}" maxlength="2000" :aria-label="`${row.code} 备注`" :model-value="row.note" placeholder="填写备注" @update:model-value="change(row,{notes:$event})"/><p v-else>{{row.note}}</p></td>
<td v-if="actions"><template v-if="assess"><el-button v-if="draft.direct_task_reviews?.[row.id]" link @click="reset(row.id)">重置</el-button><el-button type="danger" link @click="emit('remove',row)">移除</el-button></template></td>
</tr></tbody></template>
<style scoped>.direct-row .issuer{font-size:12px;color:#52637a;margin-left:8px}.direct-row p{white-space:pre-wrap;overflow-wrap:anywhere;margin:4px 0}</style>
