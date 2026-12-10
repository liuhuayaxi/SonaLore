export const escapeAuth=value=>String(value??'').replace(/[&<>"']/g,c=>'&#'+c.charCodeAt(0)+';');
export const authIcon=(name,extra='')=>`<svg class="ui-icon notion-icon${extra?' '+extra:''}" aria-hidden="true" focusable="false"><use href="/sharingnotes/vendor/notion-icons/sprite.svg#${name}"/></svg>`;
export const themeIcons=authIcon('theme-light','theme-icon theme-icon-light')+authIcon('theme-dark','theme-icon theme-icon-dark');

export function authHtml(body,{title='一起复习'}={}){return `<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover,interactive-widget=resizes-content"><meta name="color-scheme" content="light dark"><script src="/sharingnotes/theme-init.js?v=1" blocking="render"></script><title>${escapeAuth(title)} · 一起复习</title><link rel="stylesheet" href="/sharingnotes/style.css?v=qa-ai-4"><link rel="stylesheet" href="/sharingnotes/auth.css?v=auth4"><link rel="stylesheet" href="/sharingnotes/theme.css?v=chrome-glass-1"><script type="module" src="/sharingnotes/auth-page.js?v=reader-2"></script><script type="module" src="/sharingnotes/liquid.js?v=chrome-glass-1"></script></head>
<body class="auth-page">
<header class="topbar auth-topbar"><a class="brand" href="/sharingnotes/"><span class="brand-mark" aria-hidden="true">阅</span><span>一起复习<span class="brand-sub">课程笔记</span></span></a><button class="icon-button" id="auth-theme" type="button" aria-label="切换阅读配色">${themeIcons}</button></header>
<main class="auth-main">${body}</main></body></html>`;}
