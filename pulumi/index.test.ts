import { expect, test } from "bun:test";
import * as pulumi from "@pulumi/pulumi";

test("в стеке только записи cellestial.ru и docs на GitHub Pages", async () => {
  const created: Record<string, any> = {};
  Object.assign(process.env, { OS_USERNAME: "u", OS_PASSWORD: "p", OS_DOMAIN_NAME: "123456" });
  pulumi.runtime.setAllConfig({
    "selectel:domainName": "123456",
    "selectel:authUrl": "https://cloud.api.selcloud.ru/identity/v3/",
    "selectel:authRegion": "ru-9",
    "infra:dnsZone": "example.ru.",
    "infra:dnsProjectId": "dns-project",
    "infra:domain": "example.ru",
    "infra:docsDomain": "docs.example.ru",
  });
  await pulumi.runtime.setMocks({
    newResource({ name, inputs }) {
      created[name] = inputs;
      return { id: `${name}-id`, state: inputs };
    },
    call: ({ inputs }) => ({ ...inputs, id: "zone-id" }),
  }, "infra", "prod", true);
  await import("./index");
  await pulumi.runtime.disconnect();

  expect(Object.keys(created).sort()).toEqual(["app", "dns", "docs"]);
  expect(created.app).toMatchObject({ name: "example.ru.", type: "A", zoneId: "zone-id" });
  expect(created.app.records).toHaveLength(4);
  expect(created.docs).toMatchObject({ name: "docs.example.ru.", type: "CNAME" });
});
