/**
 * 验证脚本:通过 Streamable HTTP 连接本机的 MCP server
 * 运行方式(两个终端):
 *   1. npm run start
 *   2. npm run test:client
 */
import { Client } from "@modelcontextprotocol/sdk/client/index.js";
import { StreamableHTTPClientTransport } from "@modelcontextprotocol/sdk/client/streamableHttp.js";

const url = new URL(process.env.MCP_URL ?? "http://127.0.0.1:18080/mcp");
const client = new Client({ name: "test-client", version: "0.0.2" });
await client.connect(new StreamableHTTPClientTransport(url));

// 列出能力
const { tools } = await client.listTools();
const { resources } = await client.listResources();
console.log("tools:", tools.map((t) => t.name).join(", "));
console.log("resources:", resources.map((r) => r.uri).join(", "));

// 校验工具数量与名称,确保工具列表符合预期
const toolNames = tools.map((t) => t.name).sort();
if (
  toolNames.join(",") !==
  "get_requirement_detail,list_assigned_requirements,push_test_cases"
) {
  throw new Error(`工具列表不符合预期:${toolNames.join(", ")}`);
}

// 不传项目编号:查询全部被指派需求
const all = await client.callTool({
  name: "list_assigned_requirements",
  arguments: {},
});
const allData = JSON.parse(all.content[0].text);
console.log("all count:", allData.length);
if (allData.length !== 2) {
  throw new Error(`全部需求数量不符合预期:${allData.length}`);
}
// 头像字段必须剔除
if (all.content[0].text.includes('"avatar"')) {
  throw new Error("列表返回值仍包含 avatar 字段");
}

// 按项目编号过滤
const filtered = await client.callTool({
  name: "list_assigned_requirements",
  arguments: { projectNumber: "D8005" },
});
const filteredData = JSON.parse(filtered.content[0].text);
console.log("D8005 count:", filteredData.length);
if (filteredData.length !== 2) {
  throw new Error(`D8005 需求数量不符合预期:${filteredData.length}`);
}

// 详情:项目编号 + 需求 ID
const detail = await client.callTool({
  name: "get_requirement_detail",
  arguments: { project: "D8005", requirementId: "74233" },
});
const detailData = JSON.parse(detail.content[0].text);
console.log("detail ->\n" + detail.content[0].text);
if (detail.content[0].text.includes('"avatar"')) {
  throw new Error("详情返回值仍包含 avatar 字段");
}
if (
  detailData.reqNumber !== "D8005_RQ00026" ||
  detailData.description !== "" ||
  !Array.isArray(detailData.attachments)
) {
  throw new Error("详情结构与最新数据结构不一致");
}

// 详情:纯数字按项目 ID 处理
const detailById = await client.callTool({
  name: "get_requirement_detail",
  arguments: { project: "13", requirementId: "74233" },
});
if (detailById.content[0].text !== detail.content[0].text) {
  throw new Error("项目编号与项目 ID 查询详情结果不一致");
}

// 详情:未提供详情文件的需求按同一结构补齐
const detailFallback = await client.callTool({
  name: "get_requirement_detail",
  arguments: { project: "D8005", requirementId: "74234" },
});
const fallbackData = JSON.parse(detailFallback.content[0].text);
if (
  fallbackData.description !== "" ||
  !Array.isArray(fallbackData.attachments) ||
  fallbackData.shouldTest !== "1"
) {
  throw new Error("补齐后的详情结构不一致");
}

// 不存在的项目编号
const missingProject = await client.callTool({
  name: "get_requirement_detail",
  arguments: { project: "T3028", requirementId: "74233" },
});
console.log(
  "missing project ->",
  missingProject.content[0].text,
  "| isError:",
  missingProject.isError === true
);

// 推送测试用例到星云(mock):合法用例校验通过
const validCase = {
  caseId: "TC-001",
  system: "客户管理系统",
  systemFunction: "F01 需求新增",
  testPoint: "TP-002 验证正常输入新增功能正确性",
  caseName: "验证全部必填合法输入新增成功",
  priority: "高",
  caseType: "功能用例",
  testMethod: "等价类",
  precondition: "已登录且有新增入口",
  testData: "客户名称=张三",
  testSteps: "1.进入新增页 , 2.填写全部必填项 , 3.保存",
  expectedResult: "保存成功；列表出现该记录",
  basisType: "原文依据",
  remark: "prd1.md:15 => 保存成功后状态置为待审核",
  requirementGroupName: "协同平台",
  requirementName: "客户需求管理二期",
  canStore: "是",
  isDeleted: "否",
  adoptionResult: "否",
};
const pushOk = await client.callTool({
  name: "push_test_cases",
  arguments: { testCases: [validCase] },
});
const pushOkData = JSON.parse(pushOk.content[0].text);
console.log("push valid ->", pushOkData.message);
if (pushOkData.passed !== true || pushOkData.total !== 1) {
  throw new Error("合法用例推送校验结果不符合预期");
}

// 推送测试用例到星云(mock):非法用例被校验拦截
const pushFail = await client.callTool({
  name: "push_test_cases",
  arguments: {
    testCases: [
      { ...validCase, priority: "紧急", canStore: "Y", caseId: "TC001" },
    ],
  },
});
const pushFailData = JSON.parse(pushFail.content[0].text);
console.log("push invalid -> errorCount:", pushFailData.errorCount);
if (
  pushFailData.passed !== false ||
  pushFailData.errorCount !== 3 ||
  pushFail.isError !== true
) {
  throw new Error("非法用例推送校验结果不符合预期");
}

await client.close();
console.log("OK: HTTP 链路验证通过");
