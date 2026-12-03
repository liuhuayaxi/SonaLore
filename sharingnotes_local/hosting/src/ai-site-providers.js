import { unseal } from './secure-data.js';

export async function listSiteAIProviders(env, includeSecrets = false) {
  const { results } = await env.DB.prepare(`
    SELECT id,name,base_url,model,api_type,chat_limit_field,vision,priority${includeSecrets ? ",key_ciphertext,legacy_key_context" : ""}
    FROM site_ai_providers ORDER BY priority,created_at,id LIMIT ?
  `).bind(MAX_AI_BACKUPS + 1).all();
  return results;
}

export function openSiteAIKey(env, provider) {
  return unseal(provider.key_ciphertext, env.READER_CREDENTIAL_SECRET, provider.legacy_key_context || "site",
    (provider.legacy_key_context ? "ai-backup:" : "ai-provider:") + provider.id);
}

const trimmed = (value, max) => typeof value === "string" && value.length <= max ? value.trim() : "";
const bumpPolicy = (env) => env.DB.prepare("UPDATE site_ai_policy SET revision=revision+1 WHERE id=1 AND changes()=1");
