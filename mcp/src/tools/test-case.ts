/**
 * 工具:推送测试用例到星云(mock 实现)
 * 仅接收测试用例数组并做参数校验,校验通过后返回模拟推送结果,不真正调用星云接口
 */
import type { McpServer } from "@modelcontextprotocol/sdk/server/mcp.js";
import { z } from "zod";

// 枚举取值与用例清单规范保持一致
const PRIORITY_VALUES = ["高", "中", "低"];
const CASE_TYPE_VALUES = ["流程用例", "功能用例"];
const TEST_METHOD_VALUES = [
  "等价类",
  "边界值",
  "决策表",
  "状态迁移",
  "因果图",
  "正交实验",
  "场景法",
  "错误推测",
  "探索性测试",
];
const YES_NO_VALUES = ["是", "否"];
// AI用例编号:TC-编号;测试点:TP-编号 测试点名
const CASE_ID_PATTERN = /^TC-\d+$/;
const TEST_POINT_PATTERN = /^TP-\d+ \S/;
// 依据类型:原文依据 / 补充条目 / 澄清依据(C-编号)
const BASIS_TYPE_PATTERN = /^(原文依据|补充条目|澄清依据\(C-\d+\))$/;

// 单条测试用例字段定义(英文字段名,一一对应用例清单 headers)
const testCaseSchema = z.object({
  caseId: z.string().describe("AI用例编号,格式 TC-001"),
  system: z.string().describe("系统名称"),
  systemFunction: z.string().describe("系统功能"),
  testPoint: z.string().describe("测试点,格式 TP-编号 测试点名"),
  caseName: z.string().describe("用例名称,验证+场景+预期落点,不超过30字"),
  priority: z.string().describe("优先级:高/中/低"),
  caseType: z.string().describe("用例类型:流程用例/功能用例"),
  testMethod: z
    .string()
    .describe(
      "测试方法:等价类/边界值/决策表/状态迁移/因果图/正交实验/场景法/错误推测/探索性测试"
    ),
  precondition: z.string().describe("前置条件"),
  testData: z.string().describe("测试数据"),
  testSteps: z.string().describe("测试步骤,以 1. 编号起头,步骤间用 , 分隔"),
  expectedResult: z.string().describe("预期结果"),
  basisType: z
    .string()
    .describe("依据类型:原文依据/澄清依据(C-编号)/补充条目"),
  remark: z.string().describe("备注,仅写原文锚点,多个用 ;; 分隔"),
  requirementGroupName: z.string().describe("需求分组名称,可为空字符串"),
  requirementName: z.string().describe("需求名称,可为空字符串"),
  canStore: z.string().describe("是否可入库:是/否"),
  isDeleted: z.string().describe("是否删除:是/否"),
  adoptionResult: z.string().describe("采纳结果:是/否"),
});

type TestCase = z.infer<typeof testCaseSchema>;

// 单条校验错误
interface ValidationError {
  index: number;
  caseId: string;
  field: string;
  message: string;
}

// 必填(不可为空字符串)字段列表
const REQUIRED_FIELDS: Array<keyof TestCase> = [
  "caseId",
  "system",
  "systemFunction",
  "testPoint",
  "caseName",
  "priority",
  "caseType",
  "testMethod",
  "precondition",
  "testData",
  "testSteps",
  "expectedResult",
  "basisType",
];

// 校验单条用例的字段格式与枚举取值
function validateCase(
  testCase: TestCase,
  index: number
): ValidationError[] {
  const errors: ValidationError[] = [];
  const push = (field: string, message: string) => {
    errors.push({ index, caseId: testCase.caseId, field, message });
  };

  // 必填字段非空
  for (const field of REQUIRED_FIELDS) {
    if (String(testCase[field]).trim() === "") {
      push(field, "不能为空");
    }
  }

  // 编号格式与名称长度
  if (testCase.caseId.trim() !== "" && !CASE_ID_PATTERN.test(testCase.caseId)) {
    push("caseId", "格式须为 TC-数字,如 TC-001");
  }
  if (
    testCase.testPoint.trim() !== "" &&
    !TEST_POINT_PATTERN.test(testCase.testPoint)
  ) {
    push("testPoint", "格式须为 TP-编号 测试点名,如 TP-002 验证正常输入");
  }
  if (testCase.caseName.length > 30) {
    push("caseName", "长度不能超过30字");
  }
  if (
    testCase.testSteps.trim() !== "" &&
    !testCase.testSteps.startsWith("1.")
  ) {
    push("testSteps", "须以 1. 编号起头");
  }

  // 枚举与格式约束
  if (
    testCase.priority.trim() !== "" &&
    !PRIORITY_VALUES.includes(testCase.priority)
  ) {
    push("priority", `取值须为 ${PRIORITY_VALUES.join("/")}`);
  }
  if (
    testCase.caseType.trim() !== "" &&
    !CASE_TYPE_VALUES.includes(testCase.caseType)
  ) {
    push("caseType", `取值须为 ${CASE_TYPE_VALUES.join("/")}`);
  }
  if (
    testCase.testMethod.trim() !== "" &&
    !TEST_METHOD_VALUES.includes(testCase.testMethod)
  ) {
    push("testMethod", `取值须为 ${TEST_METHOD_VALUES.join("/")}`);
  }
  if (
    testCase.basisType.trim() !== "" &&
    !BASIS_TYPE_PATTERN.test(testCase.basisType)
  ) {
    push("basisType", "取值须为 原文依据/补充条目/澄清依据(C-编号)");
  }
  for (const field of ["canStore", "isDeleted", "adoptionResult"] as const) {
    if (!YES_NO_VALUES.includes(testCase[field])) {
      push(field, "取值须为 是/否");
    }
  }

  return errors;
}

// 全量校验:逐条校验 + 检验用例编号在本次推送内唯一
function validateTestCases(testCases: TestCase[]): ValidationError[] {
  const errors: ValidationError[] = [];
  const seen = new Map<string, number>();
  testCases.forEach((testCase, index) => {
    errors.push(...validateCase(testCase, index));
    const firstIndex = seen.get(testCase.caseId);
    if (firstIndex !== undefined) {
      errors.push({
        index,
        caseId: testCase.caseId,
        field: "caseId",
        message: `用例编号与第 ${firstIndex + 1} 条重复`,
      });
    } else {
      seen.set(testCase.caseId, index);
    }
  });
  return errors;
}

export function registerTestCaseTools(server: McpServer): void {
  // 工具:推送测试用例到星云(mock)
  server.registerTool(
    "push_test_cases",
    {
      title: "推送测试用例到星云",
      description:
        "接收测试用例对象数组并模拟推送到星云:先校验每条用例的字段格式、枚举取值与编号唯一性,校验通过返回模拟推送成功结果,否则返回逐条错误明细;本工具为 mock 实现,不会真正调用星云接口。",
      inputSchema: {
        testCases: z
          .array(testCaseSchema)
          .min(1)
          .describe("待推送的测试用例对象数组,字段对应用例清单 headers"),
      },
    },
    async ({ testCases }) => {
      const errors = validateTestCases(testCases);

      // 校验未通过:返回逐条错误明细
      if (errors.length > 0) {
        return {
          content: [
            {
              type: "text",
              text: JSON.stringify(
                {
                  passed: false,
                  total: testCases.length,
                  errorCount: errors.length,
                  errors,
                },
                null,
                2
              ),
            },
          ],
          isError: true,
        };
      }

      // 校验通过:返回模拟推送成功结果
      return {
        content: [
          {
            type: "text",
            text: JSON.stringify(
              {
                passed: true,
                total: testCases.length,
                message: `校验通过,已模拟推送 ${testCases.length} 条测试用例到星云`,
              },
              null,
              2
            ),
          },
        ],
      };
    }
  );
}
