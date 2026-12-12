declare module "virtual:adventure-schema" {
  const schema: typeof import("../../../../app/core/authoring/adventure-v1.schema.json");
  export default schema;
}

declare module "virtual:adventure-schema-v2" {
  const schema: typeof import("../../../../app/core/authoring/adventure-v2.schema.json");
  export default schema;
}
