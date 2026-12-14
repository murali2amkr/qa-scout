import { test as setup, expect } from '@playwright/test';
import { ROLES, authFile } from './auth';

const LOGIN = {"path": "/login", "user": "Username", "password": "Password", "submit": "Log in"};

// Log in once per role and save the session (storageState) for the tests to reuse.
for (const role of ROLES) {
  setup(`authenticate as ${role}`, async ({ page }) => {
    const key = role.toUpperCase().replace(/-/g, '_');
    const user = process.env[`APP_USER_${key}`] || process.env.APP_USER;
    const password = process.env[`APP_PASSWORD_${key}`] || process.env.APP_PASSWORD;
    setup.skip(!user || !password, `no credentials for ${role}`);
    await page.goto(LOGIN.path);
    await page.getByLabel(LOGIN.user, { exact: true }).fill(user!);
    await page.getByLabel(LOGIN.password, { exact: true }).fill(password!);
    await page.getByRole('button', { name: LOGIN.submit, exact: true }).click();
    await expect(page).not.toHaveURL(new RegExp(`${LOGIN.path}$`));
    await page.context().storageState({ path: authFile(role) });
  });
}
