const assert = require("node:assert");
const test = require("node:test");

const { total } = require("../app/orders");

test("total excludes the seeded off-by-one error", () => {
  assert.equal(total(100, 2), 200);
});
