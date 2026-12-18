/** Closed, JSON-serializable subset of JSON Schema, shared by role and project validation. */
export const integer = (minimum, maximum) => ({type: 'integer', minimum, maximum});
export const number = (minimum, maximum) => ({type: 'number', minimum, maximum});
export const choice = (...values) => ({enum: values});
export const text = (maxLength) => ({type: 'string', minLength: 1, maxLength});
export const list = (items, maxItems, minItems = 0) => ({type: 'array', items, minItems, maxItems});
export const record = (properties) => ({
  type: 'object', additionalProperties: false, properties, required: Object.keys(properties),
});
export const tagged = (...variants) => ({oneOf: variants});
export const id = {...text(48), pattern: '^[a-z][a-z0-9]*(?:[-_][a-z0-9]+)*(?![\\s\\S])'};
export const point = list(number(-1000, 1000), 3, 3);
export const size = list(number(0.001, 100), 3, 3);
export const MAX_FRAMES = 3600;
export const frame = integer(0, MAX_FRAMES);
export const interval = {start: frame, end: frame};

export class ContractError extends Error {
  constructor(code, path) {
    super(`${code} at ${path}`);
    this.name = 'ContractError';
    this.code = code;
    this.path = path;
  }
}
export const requireThat = (ok, code, path) => {
  if (!ok) throw new ContractError(code, path);
};

export function validate(schema, value, path = '$') {
  if (schema.oneOf) {
    // All unions use disjoint discriminator constants. Dispatch by tag to keep useful paths.
    const variant = schema.oneOf.find(({properties}) =>
      Object.entries(properties).some(([key, rule]) =>
        Object.hasOwn(rule, 'const') && value !== null && typeof value === 'object' &&
        Object.hasOwn(value, key) && value[key] === rule.const));
    requireThat(variant, 'UNSUPPORTED_VARIANT', path);
    validate(variant, value, path);
    return;
  }
  if (Object.hasOwn(schema, 'const')) {
    requireThat(value === schema.const, 'INVALID_VALUE', path);
  } else if (schema.enum) {
    requireThat(schema.enum.includes(value), 'INVALID_VALUE', path);
  } else if (schema.type === 'object') {
    requireThat(value !== null && typeof value === 'object' && !Array.isArray(value) &&
      [Object.prototype, null].includes(Object.getPrototypeOf(value)), 'INVALID_OBJECT', path);
    requireThat(Object.keys(value).every(key => Object.hasOwn(schema.properties, key)),
      'UNEXPECTED_FIELD', path);
    for (const key of schema.required) {
      requireThat(Object.hasOwn(value, key), 'MISSING_FIELD', `${path}.${key}`);
      validate(schema.properties[key], value[key], `${path}.${key}`);
    }
  } else if (schema.type === 'array') {
    requireThat(Array.isArray(value) && value.length >= schema.minItems &&
      value.length <= schema.maxItems, 'ARRAY_SIZE', path);
    for (let i = 0; i < value.length; i++) validate(schema.items, value[i], `${path}[${i}]`);
  } else if (schema.type === 'string') {
    requireThat(typeof value === 'string' && value.length <= 2 * schema.maxLength && [...value].length >= schema.minLength &&
      [...value].length <= schema.maxLength &&
      (!schema.pattern || new RegExp(schema.pattern, 'u').test(value)), 'INVALID_STRING', path);
  } else if (schema.type === 'integer' || schema.type === 'number') {
    const numeric = schema.type === 'integer' ? Number.isSafeInteger : Number.isFinite;
    requireThat(numeric(value) && value >= schema.minimum && value <= schema.maximum,
      'NUMBER_RANGE', path);
  } else {
    throw new Error('Unsupported built-in schema rule');
  }
}
