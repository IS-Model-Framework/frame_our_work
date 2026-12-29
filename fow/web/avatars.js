"use strict";
/* Offline 20-Avatar Cartoon Library for Frame Our Work Bots */

(function () {
  const FOW_AVATARS = [
    { id: "avatar-01", label: "三花猫", src: "/avatars/avatar-01.svg" },
    { id: "avatar-02", label: "小狐狸", src: "/avatars/avatar-02.svg" },
    { id: "avatar-03", label: "猫头鹰", src: "/avatars/avatar-03.svg" },
    { id: "avatar-04", label: "小企鹅", src: "/avatars/avatar-04.svg" },
    { id: "avatar-05", label: "柯基", src: "/avatars/avatar-05.svg" },
    { id: "avatar-06", label: "熊猫", src: "/avatars/avatar-06.svg" },
    { id: "avatar-07", label: "棕熊", src: "/avatars/avatar-07.svg" },
    { id: "avatar-08", label: "小兔", src: "/avatars/avatar-08.svg" },
    { id: "avatar-09", label: "考拉", src: "/avatars/avatar-09.svg" },
    { id: "avatar-10", label: "小浣熊", src: "/avatars/avatar-10.svg" },
    { id: "avatar-11", label: "青蛙", src: "/avatars/avatar-11.svg" },
    { id: "avatar-12", label: "小鸭", src: "/avatars/avatar-12.svg" },
    { id: "avatar-13", label: "蓝鲸", src: "/avatars/avatar-13.svg" },
    { id: "avatar-14", label: "小章鱼", src: "/avatars/avatar-14.svg" },
    { id: "avatar-15", label: "小熊猫", src: "/avatars/avatar-15.svg" },
    { id: "avatar-16", label: "小老虎", src: "/avatars/avatar-16.svg" },
    { id: "avatar-17", label: "刺猬", src: "/avatars/avatar-17.svg" },
    { id: "avatar-18", label: "梅花鹿", src: "/avatars/avatar-18.svg" },
    { id: "avatar-19", label: "树懒", src: "/avatars/avatar-19.svg" },
    { id: "avatar-20", label: "小机器人", src: "/avatars/avatar-20.svg" },
  ];

  const AVATAR_BY_ID = Object.fromEntries(FOW_AVATARS.map((item) => [item.id, item]));

  function escapeAttr(value) {
    return String(value ?? "").replace(
      /[&<>"']/g,
      (ch) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[ch],
    );
  }

  function normalizeAvatarId(raw) {
    if (!raw || typeof raw !== "string") return null;
    const trimmed = raw.trim();
    if (AVATAR_BY_ID[trimmed]) return trimmed;
    const match = trimmed.match(/(avatar-(?:0[1-9]|1[0-9]|20))(?:\.svg)?$/i);
    if (match && AVATAR_BY_ID[match[1].toLowerCase()]) {
      return match[1].toLowerCase();
    }
    return null;
  }

  function hashKey(text) {
    const str = String(text || "fow-bot");
    let h = 2166136261;
    for (let i = 0; i < str.length; i += 1) {
      h ^= str.charCodeAt(i);
      h = Math.imul(h, 16777619);
    }
    return h >>> 0;
  }

  function resolveBotAvatar(bot) {
    if (typeof bot === "string") {
      const direct = normalizeAvatarId(bot);
      if (direct) return AVATAR_BY_ID[direct];
      return FOW_AVATARS[hashKey(bot) % FOW_AVATARS.length];
    }
    const explicit = normalizeAvatarId(bot?.avatar ?? bot?.avatar_id ?? bot?.avatarId);
    if (explicit) return AVATAR_BY_ID[explicit];
    const key = bot?.bot_id || bot?.botId || bot?.stage_id || bot?.name || "fow-bot";
    return FOW_AVATARS[hashKey(key) % FOW_AVATARS.length];
  }

  function fallbackMonogram(bot, avatar) {
    const candidate =
      typeof bot === "object" && bot
        ? String(bot.name || bot.bot_id || bot.botId || avatar.label || "B").trim()
        : String(avatar.label || "B").trim();
    if (!candidate) return "B";
    const first = Array.from(candidate)[0] || "B";
    return /[a-z]/.test(first) ? first.toUpperCase() : first;
  }

  function handleBotAvatarError(img) {
    if (!img || img.dataset.botAvatarHandled === "1") return;
    img.dataset.botAvatarHandled = "1";
    img.hidden = true;
    img.setAttribute("aria-hidden", "true");
    const wrap = img.closest(".bot-avatar");
    if (!wrap) return;
    wrap.classList.add("is-fallback");
    const fb = wrap.querySelector('[data-avatar-fallback="true"]');
    if (fb) {
      fb.hidden = false;
    }
  }

  function botAvatarHtml(bot, size = 36, extraClass = "") {
    const avatar = resolveBotAvatar(bot);
    const px = Number.isFinite(Number(size)) ? Math.max(18, Math.round(Number(size))) : 36;
    const cls = extraClass ? `bot-avatar ${escapeAttr(extraClass)}` : "bot-avatar";
    const alt = escapeAttr(avatar.label);
    const tone = hashKey(avatar.id) % 6;
    const monogram = escapeAttr(fallbackMonogram(bot, avatar));
    const botTitle =
      typeof bot === "object" && bot && bot.name ? `${bot.name}（${avatar.label}）` : avatar.label;
    const fallbackAria = escapeAttr(`${botTitle} 默认头像`);
    return `<span class="${cls}" style="width:${px}px;height:${px}px;--avatar-px:${px}px" data-avatar-id="${escapeAttr(avatar.id)}" data-avatar-tone="${tone}" title="${alt}"><img src="${escapeAttr(avatar.src)}" alt="${alt}" width="${px}" height="${px}" decoding="async" data-bot-avatar-img="true" onerror="window.handleBotAvatarError&&window.handleBotAvatarError(this)" /><span class="bot-avatar-fallback" data-avatar-fallback="true" role="img" aria-label="${fallbackAria}" hidden>${monogram}</span></span>`;
  }

  if (typeof document !== "undefined") {
    document.addEventListener(
      "error",
      (event) => {
        const target = event.target;
        if (target && target.tagName === "IMG" && target.dataset?.botAvatarImg === "true") {
          handleBotAvatarError(target);
        }
      },
      true,
    );
  }

  window.FOW_AVATARS = FOW_AVATARS;
  window.FOW_AVATAR_MAP = AVATAR_BY_ID;
  window.normalizeBotAvatarId = normalizeAvatarId;
  window.resolveBotAvatar = resolveBotAvatar;
  window.handleBotAvatarError = handleBotAvatarError;
  window.botAvatarHtml = botAvatarHtml;
})();
