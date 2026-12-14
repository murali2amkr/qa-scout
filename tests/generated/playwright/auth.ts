import path from 'path';

export const ROLES: string[] = ["admin", "customer"];
export const authFile = (role: string) => path.join(__dirname, '.auth', `${role}.json`);
