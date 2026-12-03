const number = new Intl.NumberFormat("zh-CN");

export function renderAIUsage(root, usage) {
  const summary = root.querySelector("[data-ai-usage-summary]");
  const status = root.querySelector("[data-ai-usage-status]");
  const badge = root.querySelector("[data-free-calls]");
  if (badge) badge.hidden = !usage;
  summary.hidden = !usage;
  if (!usage) {
    status.textContent = "AI 统计暂时无法读取";
    status.hidden = false;
    return;
  }
  const { site, personal } = usage;
  const totals = {
    calls: site.calls + personal.calls,
    tokens: site.tokens + personal.tokens,
    "site-calls": site.calls,
    "site-tokens": site.tokens,
    "personal-calls": personal.calls,
    "personal-tokens": personal.tokens,
  };
  for (const field of summary.querySelectorAll("[data-ai-usage]")) {
    field.textContent = number.format(totals[field.dataset.aiUsage]);
  }
  if (badge) {
    const quota = usage.giftedQuota;
    badge.querySelector("[data-free-remaining]").textContent = quota
      ? number.format(Math.max(0, quota.limit - quota.used)) : "—";
    badge.querySelector("[data-free-used]").textContent = number.format(quota?.used ?? site.calls);
  }
  const details = [
    badge && !usage.giftedQuota ? "今日免费剩余次数暂时无法读取。" : "",
    site.estimatedCalls ? `站点赠送含 ${number.format(site.estimatedCalls)} 次按预留量计入的调用。` : "",
    personal.missingTokenCalls ? `个人 API 有 ${number.format(personal.missingTokenCalls)} 次调用缺少 Token 数据。` : "",
  ].filter(Boolean).join(" ");
  status.textContent = details;
  status.hidden = !details;
}
