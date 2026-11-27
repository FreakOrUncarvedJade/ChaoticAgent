<template>
  <div class="auth-shell">
    <div class="auth-brand">
      <div class="logo">SSA</div>
      <h1>智能排班 Agent</h1>
      <p class="hint">约束驱动、可审核、可追溯的企业排班工作台</p>
    </div>
    <div class="auth-card card"><router-view /></div>
  </div>
</template>

<style scoped>
.auth-shell {
  min-height: 100vh;
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 24px;
  padding: 24px;
}
.auth-brand { text-align: center; }
.auth-brand h1 { margin: 8px 0 4px; font-size: 22px; }
.logo {
  width: 44px;
  height: 44px;
  margin: 0 auto;
  display: grid;
  place-items: center;
  border-radius: 12px;
  background: var(--primary);
  color: var(--primary-contrast);
  font-weight: 700;
  letter-spacing: 1px;
}
.auth-card { width: 100%; max-width: 360px; box-shadow: var(--shadow); }
</style>
