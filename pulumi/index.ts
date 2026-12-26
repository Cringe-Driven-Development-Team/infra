import * as pulumi from "@pulumi/pulumi";
import * as selectel from "@pulumi/selectel";
import { credentialsFromEnv } from "./bootstrap/selectel-s3";

// Проект законсервирован: серверов нет, осталась DNS-зона с двумя сайтами на GitHub Pages.
const cfg = new pulumi.Config();
const selectelCfg = new pulumi.Config("selectel");
const credentials = credentialsFromEnv(process.env);
const projectId = cfg.require("dnsProjectId");

// Логические имена ресурсов прежние: переименование пересоздало бы записи.
const provider = new selectel.Provider("dns", {
  projectId,
  domainName: selectelCfg.require("domainName"),
  authUrl: selectelCfg.require("authUrl"),
  authRegion: selectelCfg.require("authRegion"),
  username: credentials.username,
  password: pulumi.secret(credentials.password),
});
const zone = selectel.getDomainsZoneV2Output({ name: cfg.require("dnsZone"), projectId }, { provider });

const record = (name: string, domain: string, type: string, contents: string[]) =>
  new selectel.DomainsRrsetV2(name, {
    zoneId: zone.id,
    projectId,
    ttl: 300,
    name: `${domain}.`,
    type,
    records: contents.map((content) => ({ content })),
  }, { provider, deleteBeforeReplace: true });

// На вершине зоны CNAME невозможен, поэтому адреса GitHub Pages:
// https://docs.github.com/pages/configuring-a-custom-domain-for-your-github-pages-site
record("app", cfg.require("domain"), "A", ["185.199.108.153", "185.199.109.153", "185.199.110.153", "185.199.111.153"]);
record("docs", cfg.require("docsDomain"), "CNAME", ["cringe-driven-development-team.github.io."]);
