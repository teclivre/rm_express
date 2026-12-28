/* ========================================================================
   RM Express - Live Sync (Polling Seguro)
   ---------------------------------------
   Atualização automática a cada 1 segundo de forma segura:
   - Pausa quando a aba está oculta (document.hidden)
   - Pausa enquanto houver modal/drawer aberto
   - Pausa enquanto o usuário estiver digitando/focado em campos
   - Evita requisições simultâneas no mesmo alvo
   - Alvos de 1s: apenas indicador de status/relógio e carência de 30 min
   - Alvos leves (#tabela-vagas, #lista-vagas, #minhas-diarias):
       atualização condicional via ETag/If-None-Match com fallback de 5s em carga alta
   ======================================================================== */

(function () {
  "use strict";

  // -----------------------------------------------------------------------
  // Estado global
  // -----------------------------------------------------------------------
  const STATE = {
    // Alvos registrados e seus intervalos/timers
    targets: new Map(), // key => { el, url, intervalMs, lastEtag, timer, inflight, fallbackTimer, heavy }

    // Controle de carga alta (ativa quando muitas requisições demoram)
    highLoad: false,

    // Último timestamp de atividade do usuário (digitação/foco)
    lastUserActivity: Date.now(),

    // Contador de requisições em voo para detecção de carga alta
    inflightCount: 0,
  };

  // -----------------------------------------------------------------------
  // Helpers
  // -----------------------------------------------------------------------

  function log(msg) {
    // eslint-disable-next-line no-console
    if (window.DEBUG_LIVE_SYNC) console.log("[live-sync]", msg);
  }

  /* -----------------------------------------------------------------------
     Estado da aba ativa do painel empresa (persistido em sessionStorage/cookie)
     ----------------------------------------------------------------------- */
  function lerAbaAtiva() {
    try {
      const el = document.getElementById("tabela-vagas");
      const v = el && el.getAttribute("data-active-tab");
      if (v && v !== "abertas") return v;
      const ss = sessionStorage.getItem("rm_empresa_aba");
      if (ss && ss !== "abertas") return ss;
    } catch (_) {}
    return null;
  }

  /* -----------------------------------------------------------------------
     Diff por id das linhas da tabela de vagas (sem piscar a tabela inteira)
     ----------------------------------------------------------------------- */

  const DIFF_FADE_MS = 180;

  /**
   * Aplica diff por id entre as linhas atuais de <tbody> e um novo HTML.
   * - Linhas iguais (mesmo id e mesma assinatura): mantidas no DOM (não removem/re-renderizam/animam).
   * - Linha removida: fade-out 180ms e remove apenas aquele <tr>.
   * - Linha nova ou assinatura diferente: troca apenas aquela linha com .vaga-row--updated / .vaga-row--entering.
   * - Respeita prefers-reduced-motion.
   */
  function aplicarDiffVagas(tbody, newHtml) {
    const reducedMotion = window.matchMedia("(prefers-reduced-motion: reduce)").matches;

    const wrapper = document.createElement("div");
    wrapper.innerHTML = newHtml;
    const newChildren = Array.from(wrapper.children).filter((el) => el.tagName);

    const newById = new Map();
    const newOrder = [];
    const newSig = new Map();
    for (const el of newChildren) {
      const id = el.getAttribute("data-vaga-id");
      if (id) {
        newById.set(id, el);
        newOrder.push(id);
        newSig.set(id, el.getAttribute("data-vaga-sig") || "");
      }
    }
    const newIdSet = new Set(newOrder);

    const oldById = new Map();
    for (const el of tbody.querySelectorAll("[data-vaga-id]")) {
      oldById.set(el.getAttribute("data-vaga-id"), el);
    }

    // 1. Linhas removidas: fade-out suave (permanecem no DOM até a animação acabar)
    const toRemove = [];
    for (const [id, el] of oldById) {
      if (!newIdSet.has(id)) {
        toRemove.push(el);
        el.classList.add("vaga-row--removing");
      }
    }

    setTimeout(() => {
      // Remove apenas as linhas que saíram
      for (const el of toRemove) {
        if (el.parentElement === tbody) el.remove();
      }

      // 2. Reconstrói filhos em ordem nova, reaproveitando elementos inalterados
      const frag = document.createDocumentFragment();
      for (const el of newChildren) {
        const id = el.getAttribute("data-vaga-id");
        let useEl;
        let changed = false;
        if (id) {
          const oldEl = oldById.get(id);
          const oldSig = oldEl ? oldEl.getAttribute("data-vaga-sig") : null;
          const nSig = newSig.get(id);
          if (oldEl && oldSig === nSig) {
            useEl = oldEl; // inalterada: mantém o elemento no DOM (apenas reposiciona)
          } else {
            useEl = newById.get(id);
            changed = true;
          }
        } else {
          useEl = el; // linha sem id (grupo/total/vazio): re-renderiza normalmente
          changed = true;
        }
        if (changed && id) {
          // Nova ou alterada: anima apenas esse item
          useEl.classList.add(
            oldById.has(id) ? "vaga-row--updated" : "vaga-row--entering"
          );
          if (!reducedMotion) {
            setTimeout(() => {
              useEl.classList.remove("vaga-row--updated", "vaga-row--entering");
            }, 240);
          }
        }
        frag.appendChild(useEl);
      }

      tbody.replaceChildren(frag);

      // Re-renderiza ícones Lucide nas linhas afetadas
      try {
        if (window.lucide && typeof window.lucide.createIcons === "function") {
          window.lucide.createIcons(tbody);
        }
      } catch (_) {}
    }, DIFF_FADE_MS);
  }

  /* Exposta para uso externo (ex: HTMX beforeSwap da tabela) */
  window.RMDiffVagas = { aplicarDiffVagas };

  function hasModalOpen() {
    // Modal/drawer aberto via classes ou container não vazio
    if (document.body.classList.contains("modal-open")) return true;
    const modalContainer = document.getElementById("modal-container");
    if (modalContainer && modalContainer.children.length > 0) return true;
    // Também verifica modais injetados diretamente no body
    if (document.querySelector(".modal-box")) return true;
    return false;
  }

  function isUserTypingOrFocused() {
    const active = document.activeElement;
    if (!active) return false;
    const tag = active.tagName;
    return (
      tag === "INPUT" ||
      tag === "TEXTAREA" ||
      tag === "SELECT" ||
      active.isContentEditable === true
    );
  }

  function shouldPause() {
    if (document.hidden) return true;
    if (hasModalOpen()) return true;
    // Pausa se o usuário interagiu há menos de 2 segundos (digitando)
    if (isUserTypingOrFocused()) return true;
    if (Date.now() - STATE.lastUserActivity < 2000) return true;
    return false;
  }

  // -----------------------------------------------------------------------
  // Registro de alvos
  // -----------------------------------------------------------------------

  /**
   * Registra um alvo de polling.
   * @param {string} key - identificador único (ex: 'tabela-vagas')
   * @param {string} url - URL para requisição
   * @param {Object} opts - { intervalMs, heavy, method, headers, onUpdate }
   */
  function registerTarget(key, url, opts = {}) {
    if (STATE.targets.has(key)) {
      log("Target já registrado: " + key);
      return;
    }
    STATE.targets.set(key, {
      key,
      url,
      intervalMs: opts.intervalMs || 1000,
      heavy: opts.heavy || false,
      method: opts.method || "GET",
      headers: opts.headers || {},
      onUpdate: opts.onUpdate || null,
      timer: null,
      fallbackTimer: null,
      inflight: false,
      lastEtag: null,
      lastModified: null,
    });
    log("Registrado target: " + key + " (" + opts.intervalMs + "ms, heavy=" + opts.heavy + ")");
  }

  function unregisterTarget(key) {
    const t = STATE.targets.get(key);
    if (!t) return;
    if (t.timer) clearInterval(t.timer);
    if (t.fallbackTimer) clearTimeout(t.fallbackTimer);
    STATE.targets.delete(key);
    log("Desregistrado target: " + key);
  }

  // -----------------------------------------------------------------------
  // Requisição condicional (ETag / If-None-Match / X-State-Version)
  // -----------------------------------------------------------------------

  function fetchTarget(t) {
    if (t.inflight) {
      log("Requisição em andamento para " + t.key + ", ignorando");
      return;
    }
    if (shouldPause()) {
      log("Pausado (oculto/modal/digitando): " + t.key);
      return;
    }

    t.inflight = true;
    STATE.inflightCount++;
    if (STATE.inflightCount > 3) STATE.highLoad = true;

    // Preserva a aba ativa na tabela de vagas do painel empresa
    let requestUrl = t.url;
    if (t.key === "tabela-vagas") {
      const aba = lerAbaAtiva();
      const sep = requestUrl.indexOf("?") < 0 ? "?" : "&";
      if (aba) requestUrl += sep + "aba=" + encodeURIComponent(aba);
    }

    const headers = {
      Accept: "text/html, application/json",
      ...t.headers,
    };
    if (t.lastEtag) headers["If-None-Match"] = t.lastEtag;
    if (t.lastModified) headers["If-Modified-Since"] = t.lastModified;

    // Em carga alta, alvos leves usam fallback maior (não re-fetch agressivo)
    const effectiveInterval = STATE.highLoad && t.heavy ? Math.max(t.intervalMs, 5000) : t.intervalMs;

    fetch(requestUrl, { method: t.method, headers })
      .then((response) => {
        // 304 Not Modified / 204 No Content => nada mudou, não re-renderiza
        if (response.status === 304 || response.status === 204) {
          log("Sem alterações (304/204) para " + t.key);
          t.lastEtag = response.headers.get("ETag") || t.lastEtag;
          t.lastModified = response.headers.get("Last-Modified") || t.lastModified;
          scheduleNext(t, effectiveInterval);
          return null;
        }
        if (!response.ok) {
          log("Erro HTTP " + response.status + " para " + t.key);
          scheduleNext(t, effectiveInterval);
          return null;
        }

        // Captura ETag / Last-Modified / X-State-Version da resposta
        t.lastEtag = response.headers.get("ETag") || null;
        t.lastModified = response.headers.get("Last-Modified") || null;
        const stateVersion = response.headers.get("X-State-Version");
        if (stateVersion) {
          t.lastStateVersion = stateVersion;
        }

        return response.text();
      })
      .then((html) => {
        if (!html) return;
        // Se houver callback de atualização, chama; senão faz swap direto via HTMX
        if (t.onUpdate) {
          t.onUpdate(html, t);
        } else if (window.htmx) {
          const elt = document.getElementById(t.key);
          if (elt) {
            // Usa o HTML ja obtido pelo fetch acima para evitar requisicao duplicada
            // com If-None-Match que retornaria 304 e limparia o alvo via HTMX.
            elt.innerHTML = html;
            // Re-processa atributos HTMX no novo conteudo
            try { if (window.htmx.process) window.htmx.process(elt); } catch (_) {}
            // Re-renderiza icones Lucide nas novas linhas
            try { if (window.lucide && typeof window.lucide.createIcons === "function") window.lucide.createIcons(elt); } catch (_) {}
          }
        }
      })
      .catch((err) => {
        log("Erro na requisição de " + t.key + ": " + err.message);
      })
      .finally(() => {
        t.inflight = false;
        STATE.inflightCount = Math.max(0, STATE.inflightCount - 1);
        if (STATE.inflightCount <= 2) STATE.highLoad = false;
        scheduleNext(t, effectiveInterval);
      });
  }

  function scheduleNext(t, intervalMs) {
    if (t.timer) clearInterval(t.timer);
    if (t.fallbackTimer) clearTimeout(t.fallbackTimer);

    // Se estiver pausado, não agenda nada; será retomado quando voltar
    if (shouldPause()) {
      log("Pausado, aguardando retomada: " + t.key);
      return;
    }

    // Alvos leves em carga alta usam fallback de 5s
    const nextMs = STATE.highLoad && t.heavy ? Math.max(intervalMs, 5000) : intervalMs;

    t.timer = setInterval(() => {
      fetchTarget(t);
    }, nextMs);

    // Disparo imediato na primeira ativação
    if (t._firstRun !== true) {
      t._firstRun = true;
      setTimeout(() => fetchTarget(t), 100);
    }
  }

  // -----------------------------------------------------------------------
  // Loop de controle global (verifica condições de pausa a cada 500ms)
  // -----------------------------------------------------------------------

  function controlLoop() {
    const now = Date.now();

    // Atualiza estado de carga alta baseado no número de requisições em voo
    if (STATE.inflightCount > 3) STATE.highLoad = true;
    else if (STATE.inflightCount === 0) STATE.highLoad = false;

    STATE.targets.forEach((t) => {
      const paused = shouldPause();

      if (paused) {
        // Pausa: cancela timers mas mantém registro para retomar depois
        if (t.timer) {
          clearInterval(t.timer);
          t.timer = null;
          log("Pausado: " + t.key);
        }
        if (t.fallbackTimer) {
          clearTimeout(t.fallbackTimer);
          t.fallbackTimer = null;
        }
        return;
      }

      // Retomada: agenda se não houver timer ativo
      if (!t.timer && !t.inflight) {
        log("Retomado: " + t.key);
        scheduleNext(t, t.intervalMs);
      }
    });

    requestAnimationFrame(controlLoop);
  }

  // -----------------------------------------------------------------------
  // Detecção de atividade do usuário (digitação/foco)
  // -----------------------------------------------------------------------

  function setupUserActivityTracking() {
    const events = ["focusin", "focusout", "input", "keydown", "keyup", "mousedown", "click"];
    const handler = (e) => {
      STATE.lastUserActivity = Date.now();
      // Se saiu do foco de input, marca atividade imediata para não travar
      if (e.type === "focusout") {
        STATE.lastUserActivity = Date.now() - 2500;
      }
    };
    events.forEach((ev) => document.addEventListener(ev, handler, true));
  }

  // -----------------------------------------------------------------------
  // Alvos de 1 segundo (relógio/status + carência)
  // -----------------------------------------------------------------------

  function initFastTargets() {
    // Indicador de status / relógio de sincronia (1s exato)
    const syncIndicator = document.getElementById("sync-status") || document.getElementById("indicador-sincronia");
    if (syncIndicator) {
      registerTarget("sync-status", "/empresas/api/sync-status", {
        intervalMs: 1000,
        heavy: false,
        headers: { Accept: "application/json" },
        onUpdate: function (html) {
          try {
            const data = JSON.parse(html);
            if (data.status) syncIndicator.textContent = data.status;
            if (data.timestamp) syncIndicator.setAttribute("data-atualizado", data.timestamp);
          } catch (_) {
            // Se não for JSON, apenas ignora ou exibe texto bruto
            syncIndicator.textContent = html.trim() || "Sincronizado";
          }
        },
      });
    }

    // Contador de carência de 30 min (opcional, 1s)
    const carenciaEl = document.getElementById("contador-carencia") || document.getElementById("carencia-30min");
    if (carenciaEl) {
      registerTarget("carencia-30min", "/empresas/api/carencia", {
        intervalMs: 1000,
        heavy: false,
        headers: { Accept: "application/json" },
        onUpdate: function (html) {
          carenciaEl.textContent = html.trim();
        },
      });
    }
  }

  // -----------------------------------------------------------------------
  // Alvos leves (tabelas/listas com ETag condicional)
  // -----------------------------------------------------------------------

  function initLightTargets() {
    // #tabela-vagas (Portal Empresa)
    const tabelaVagas = document.getElementById("tabela-vagas");
    if (tabelaVagas) {
      registerTarget("tabela-vagas", "/empresas/vagas-partial", {
        intervalMs: 5000,
        heavy: true,
        headers: { Accept: "text/html" },
        onUpdate: function (html) {
          // Diff por id: atualiza apenas o item alterado, sem piscar a tabela
          window.RMDiffVagas.aplicarDiffVagas(tabelaVagas, html);
        },
      });
    }

    // #lista-vagas (Portal Profissional)
    const listaVagas = document.getElementById("lista-vagas");
    if (listaVagas) {
      registerTarget("lista-vagas", "/profissionais/vagas-partial", {
        intervalMs: 5000,
        heavy: true,
        headers: { Accept: "text/html" },
      });
    }

    // #minhas-diarias (Portal Profissional)
    const minhasDiarias = document.getElementById("minhas-diarias");
    if (minhasDiarias) {
      registerTarget("minhas-diarias", "/profissionais/diarias-partial", {
        intervalMs: 5000,
        heavy: true,
        headers: { Accept: "text/html" },
      });
    }
  }

  // -----------------------------------------------------------------------
  // Inicialização
  // -----------------------------------------------------------------------

  function init() {
    log("Inicializando live-sync.js");
    setupUserActivityTracking();
    initFastTargets();
    initLightTargets();
    requestAnimationFrame(controlLoop);
    log("live-sync.js inicializado com " + STATE.targets.size + " target(s)");
  }

  // Expõe API global para uso externo (ex: pausar/retomar manualmente)
  window.RMLiveSync = {
    register: registerTarget,
    unregister: unregisterTarget,
    pause: function () {
      STATE.targets.forEach((t) => {
        if (t.timer) clearInterval(t.timer);
        if (t.fallbackTimer) clearTimeout(t.fallbackTimer);
        t.timer = null;
        t.fallbackTimer = null;
      });
    },
    resume: function () {
      STATE.targets.forEach((t) => {
        if (!t.timer && !t.inflight) scheduleNext(t, t.intervalMs);
      });
    },
    status: function () {
      return {
        targets: Array.from(STATE.targets.keys()),
        highLoad: STATE.highLoad,
        inflight: STATE.inflightCount,
        paused: shouldPause(),
      };
    },
  };

  // Inicia quando o DOM estiver pronto
  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", init);
  } else {
    init();
  }
})();
