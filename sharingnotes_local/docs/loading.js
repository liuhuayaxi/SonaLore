export const loadingMarkup =
  '<span class="loading-spinner" role="img" aria-label="加载中"></span>';

export function loadingIndicator(label = "加载中") {
  const spinner = document.createElement("span");
  spinner.className = "loading-spinner";
  spinner.setAttribute("role", "img");
  spinner.setAttribute("aria-label", label);
  return spinner;
}
