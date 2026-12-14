const { defineConfig } = require('cypress');

// Test credentials come from APP_USER_<ROLE> / APP_PASSWORD_<ROLE> environment variables.
const appEnv = Object.fromEntries(
  Object.entries(process.env).filter(([k]) => k.startsWith('APP_')),
);

module.exports = defineConfig({
  e2e: {
    baseUrl: process.env.BASE_URL || "http://127.0.0.1:5000",
    specPattern: 'cypress/e2e/**/*.cy.js',
    supportFile: 'cypress/support/e2e.js',
    video: false,
  },
  env: appEnv,
});
