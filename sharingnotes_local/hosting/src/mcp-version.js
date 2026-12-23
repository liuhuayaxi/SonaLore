import {ORIGIN} from './origin.js';

export const MCP_VERSION = '1.7.0';
// Bump the configuration version only when clients need to set up the connection again.
export const MCP_CONFIG_VERSION = 1;
const VERSION_PARAM = 'config_version';
export const MCP_INSTALL_URL = `${ORIGIN}/mcp?${VERSION_PARAM}=${MCP_CONFIG_VERSION}`;
const GUIDE_URL = `${ORIGIN}/connections/guide`;

export function mcpVersionStatus(url = MCP_INSTALL_URL) {
  const versions = new URL(url).searchParams.getAll(VERSION_PARAM);
  // The original setup instructions distributed /mcp without a version marker.
  const [marker = '0'] = versions;
  const parsed = Number(marker);
  const valid = versions.length <= 1 && /^(0|[1-9]\d*)$/.test(marker) && Number.isSafeInteger(parsed);
  const installed = valid ? parsed : null;
  let status = 'unknown';
  if (installed === MCP_CONFIG_VERSION) status = 'current';
  if (installed !== null && installed < MCP_CONFIG_VERSION) status = 'update_required';
  const message = {
    update_required: `当前使用旧版 Sharing Notes MCP 连接，需要更新。请打开配置教程 ${GUIDE_URL}，复制最新地址，在 AI 客户端移除旧连接并重新添加，再完成 OAuth 授权。`,
    current: 'Sharing Notes MCP 连接已是最新配置。',
    unknown: '无法确认此 Sharing Notes MCP 连接的配置版本。',
  }[status];
  return {
    status,
    server_version: MCP_VERSION,
    installed_config_version: installed,
    latest_config_version: MCP_CONFIG_VERSION,
    message,
    install_url: MCP_INSTALL_URL,
    guide_url: GUIDE_URL,
  };
}
