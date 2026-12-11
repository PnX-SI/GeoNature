import { defineConfig } from 'cypress';

export default defineConfig({
  experimentalStudio: true,
  projectId: 'r36uo2',
  videosFolder: 'cypress/videos',
  screenshotsFolder: 'cypress/screenshots',
  fixturesFolder: 'cypress/fixtures',
  defaultCommandTimeout: 10000,
  requestTimeout: 10000,
  video: false,
  e2e: {
    // We've imported your old cypress plugins here.
    // You may want to clean this up later by importing these.
    setupNodeEvents(on, config) {
      return require('./cypress/plugins/index.js')(on, config);
    },
    baseUrl: 'http://127.0.0.1:4200',
    specPattern: [
      'cypress/e2e/**/*spec.{js,jsx,ts,tsx}',
      // Tests des modules liés dans frontend/external_modules/<module> (ex. monitoring)
      'external_modules/*/cypress/e2e/**/*spec.{js,jsx,ts,tsx}',
    ],
    downloadsFolder: 'cypress/downloads',
    retries: 2,
  },
});
