import '@testing-library/cypress/add-commands';

const LOGIN = {"path": "/login", "user": "Username", "password": "Password", "submit": "Log in"};

// Log in once per role and cache the session (cy.session) across tests.
Cypress.Commands.add('loginAs', (role) => {
  const key = role.toUpperCase().replace(/-/g, '_');
  const user = Cypress.env(`APP_USER_${key}`) || Cypress.env('APP_USER');
  const password = Cypress.env(`APP_PASSWORD_${key}`) || Cypress.env('APP_PASSWORD');
  cy.session(role, () => {
    cy.visit(LOGIN.path);
    cy.findByLabelText(LOGIN.user).type(user);
    cy.findByLabelText(LOGIN.password).type(password, { log: false });
    cy.findByRole('button', { name: LOGIN.submit }).click();
    cy.location('pathname').should('not.eq', LOGIN.path);
  }, {
    validate() {
      cy.request({ url: '/', followRedirect: false }).then((res) => {
        expect(res.redirectedToUrl || '').not.to.contain(LOGIN.path);
      });
    },
  });
});
