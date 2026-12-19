import { type Account, Notes, Streams } from "./index.js";

const permission: Notes = Notes.DELETE;
const account: Account = { permissions: ["notes:remove"] };
if (!account.permissions.includes(permission)) throw new Error("Missing grant");
console.log(permission, Streams.WATCH);
