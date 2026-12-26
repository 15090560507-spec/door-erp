// One JSON request over stdin. Never place customer data in command arguments.
const { readFileSync } = require("node:fs");
const { reviewIntake } = require("./dist/intakeRules.js");
const { DEFAULT_FORM_DATA } = require("./dist/types.js");
const { patch, question } = JSON.parse(readFileSync(0, "utf8"));
const { pending } = reviewIntake(DEFAULT_FORM_DATA, patch, question);
process.stdout.write(JSON.stringify({ pending }));
