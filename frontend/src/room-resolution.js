let registry = [];
export function configureRooms(value) {
  if (!Array.isArray(value) || !value.length || value.some(room => !room?.modelKey || !room?.roomCode || !Array.isArray(room.locationAliases) || !room.locationAliases.length)) throw new Error('Room configuration is unavailable.');
  registry = value;
}
const norm = value => value.trim().toLowerCase().replace(/\s+/g, ' ');
export function resolveRoom(location) {
  if (typeof location !== 'string' || !location.trim()) return null;
  const parts = new Set(location.split(',').map(norm).filter(Boolean));
  const codes = registry.filter(room => parts.has(norm(room.roomCode))).map(room => room.modelKey);
  const aliases = registry.filter(room => room.locationAliases.some(alias => parts.has(norm(alias)))).map(room => room.modelKey);
  return codes.length === 1 && aliases.length === 1 && codes[0] === aliases[0] ? codes[0] : null;
}
export function roomCompatibility(modelKey, location) {
  const room = resolveRoom(location);
  return !room || !registry.some(entry => entry.modelKey === modelKey) ? 'unknown' : room === modelKey ? 'same' : 'mismatch';
}
export function roomLabel(modelKey) {
  const room = registry.find(entry => entry.modelKey === modelKey);
  return room ? `${room.locationAliases[0]} (${room.roomCode})` : '';
}
export function effectiveRoom(activeModelKey, modelFilterKey) {
  const modelKey = activeModelKey || modelFilterKey;
  return modelKey && roomLabel(modelKey) ? modelKey : null;
}
