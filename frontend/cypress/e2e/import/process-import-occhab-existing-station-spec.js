import { v4 as uuidv4 } from 'uuid';
import { USERS } from './constants/users';
import { VIEWPORTS } from './constants/common';

// ////////////////////////////////////////////////////////////////////////////
// Habitats imported into an existing station, referenced only by its UUID: the
// station columns are not in the file, so its mandatory fields (date, geometry,
// dataset...) must not be required, and the habitats must be attached to the
// existing station.
// ////////////////////////////////////////////////////////////////////////////

const USER = USERS[0];
const VIEWPORT = VIEWPORTS[0];
const DESTINATION_CODE = 'occhab';
const DESTINATION_NAME = 'Occhab';
const STATION_FIELDMAPPING = 'Occhab';

// Files built with fresh UUIDs on each attempt, so that retries and reruns do not collide
function buildFiles() {
  const stationUuid = uuidv4();
  return {
    // Columns named after the "Occhab" field mapping
    station: [
      'uuid_station;date_debut;geometry;uuid_habitat;nom_cite;cd_hab',
      `${stationUuid};17/11/2023;POINT(3.634 44.399);${uuidv4()};prairie;24`,
    ].join('\n'),
    // Only the UUID of the existing station, no other station column
    habitats: [
      'uuid_station;uuid_habitat;nom_cite;cd_hab',
      `${stationUuid};${uuidv4()};prairie;24`,
    ].join('\n'),
  };
}

const importIds = [];

function uploadFile(content, fileName) {
  cy.get('[data-qa="import-new-upload-file"]').selectFile(
    { contents: Cypress.Buffer.from(content), fileName, mimeType: 'text/csv' },
    { force: true }
  );
  cy.get('[data-qa="import-new-upload-validate"]').should('be.visible').click();
}

function selectColumn(fieldName, column) {
  cy.get(`[data-qa="import-fieldmapping-theme-${fieldName}"]`)
    .should('exist')
    .click()
    .get('ng-dropdown-panel')
    .get('.ng-option')
    .contains(column)
    .then((option) => {
      cy.wrap(option).should('exist').click();
    });
}

function openEntityTab(entityLabel) {
  cy.get(`[data-qa="import-entity-tab-${entityLabel}"]`).should('exist').click();
}

function selectFieldMapping(mappingName) {
  cy.get('[data-qa="import-fieldmapping-selection-select"]')
    .should('exist')
    .click()
    .get('ng-dropdown-panel')
    .get('.ng-option')
    .contains(mappingName)
    .then((option) => {
      cy.wrap(option).should('exist').click();
    });
}

function selectFirstDataset() {
  cy.get('[data-qa="import-fieldmapping-theme-constant-unique_dataset_id"] ng-select')
    .should('exist')
    .click()
    .get('ng-dropdown-panel')
    .get('.ng-option')
    .first()
    .click();
}

function validateFieldMapping() {
  cy.get('[data-qa="import-new-fieldmapping-model-validate"]')
    .should('exist')
    .should('be.enabled')
    .click();
  cy.get('[data-qa="import-fieldmapping-saving-modal-cancel"]')
    .should('exist')
    .should('be.enabled')
    .click();
}

// Runs the verification and the import, then returns the finished import (from the API)
function verifyAndExecuteImport() {
  // Leaving the report page before its chart is rendered makes Bokeh throw "could not find
  // #chartreport HTML tag" (ignored as in the backToImportList command)
  cy.on('uncaught:exception', (err) => !err.message.includes('#chartreport'));
  cy.verifyImport();
  cy.executeImport();
  cy.url({ timeout: 60000 }).should('match', /\/import\/occhab\/\d+\/report/);
  return cy.url().then((url) => {
    const importId = Number(url.match(/\/import\/occhab\/(\d+)\/report/)[1]);
    importIds.push(importId);
    return cy
      .request(
        'GET',
        `${Cypress.env('apiEndpoint')}import/${DESTINATION_CODE}/imports/${importId}/`
      )
      .its('body');
  });
}

function startImport() {
  cy.visitImport();
  cy.startImport();
  cy.pickDestination(DESTINATION_NAME);
}

describe('Import - habitats into an existing station', () => {
  beforeEach(() => {
    cy.viewport(VIEWPORT.width, VIEWPORT.height);
    cy.geonatureLogin(USER.login.username, USER.login.password);
  });

  after(() => {
    // Children first: habitats of the second import reference the station of the first one
    cy.geonatureLogin(USER.login.username, USER.login.password);
    [...importIds].reverse().forEach((importId) => cy.deleteImport(importId, DESTINATION_CODE));
  });

  it('Should import habitats into a station only referenced by its UUID', () => {
    const files = buildFiles();

    // 1. Create the station (with one habitat)
    startImport();
    uploadFile(files.station, 'occhab_station.csv');
    cy.configureImportFile();
    selectFieldMapping(STATION_FIELDMAPPING);
    selectFirstDataset();
    validateFieldMapping();
    verifyAndExecuteImport().then((imprt) => {
      expect(imprt.statistics.station_count).to.equal(1);
      expect(imprt.statistics.habitat_count).to.equal(1);
    });

    // 2. Add a habitat to this station: only the station UUID is mapped, the station
    //    mandatory fields (date, geometry, dataset) are not required
    startImport();
    uploadFile(files.habitats, 'occhab_habitats_existing_station.csv');
    cy.configureImportFile();
    openEntityTab('Station');
    selectColumn('unique_id_sinp_station', 'uuid_station');
    openEntityTab('Habitat');
    selectColumn('unique_id_sinp_habitat', 'uuid_habitat');
    selectColumn('nom_cite', 'nom_cite');
    selectColumn('cd_hab', 'cd_hab');
    validateFieldMapping();
    verifyAndExecuteImport().then((imprt) => {
      expect(imprt.statistics.station_count ?? 0).to.equal(0);
      expect(imprt.statistics.habitat_count).to.equal(1);
      cy.request(
        'GET',
        `${Cypress.env('apiEndpoint')}import/${DESTINATION_CODE}/imports/${imprt.id_import}/errors`
      )
        .its('body')
        .then((errors) => {
          // Only the warning telling that the station already exists (not imported again)
          const errorTypes = errors.map((error) => error.type.name);
          expect(errorTypes.filter((name) => name !== 'SKIP_EXISTING_UUID')).to.be.empty;
        });
    });
  });
});
