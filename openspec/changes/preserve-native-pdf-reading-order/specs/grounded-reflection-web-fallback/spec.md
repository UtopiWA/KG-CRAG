## ADDED Requirements

### Requirement: 公式转写不得掩盖来源缺损

公式问答 MUST 区分完整等式与局部因子，保留来源可确认的左右两侧、运算结构和条件；缺失或字形不明时 MUST 明确不确定，MUST NOT 从记忆补齐后声称原文已支持。Markdown/KaTeX 渲染成功 MUST NOT 代替来源准确性核查。

#### Scenario: 原文只保留一个概率因子

- **WHEN** 用户要求完整概率公式，而输入只有部分因子或乱码
- **THEN** 不能将该因子作为完整公式发布，说明来源边界
