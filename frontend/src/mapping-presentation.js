function present(value) { return typeof value === 'string' && value.trim() ? value : ''; }

export function fullIfcDisplayName(mapping, indexedElement) {
  return mapping?.ifc_verified_available ? present(mapping.ifc_name) : mapping && Object.hasOwn(mapping, 'ifc_verified_available') ? '' : present(mapping?.ifc_name) || present(indexedElement?.name) || '';
}

export function mappingDisplayName(mapping, asset, indexedElement) {
  const stored = present(mapping?.display_name);
  if (stored) return stored;
  const assetName = present(asset?.name) || present(mapping?.itemit_name);
  const ifcName = fullIfcDisplayName(mapping, indexedElement);
  if (ifcName && assetName) return ifcName.length <= assetName.length ? ifcName : assetName;
  return ifcName || assetName || 'Unnamed mapped asset';
}

// New mapping responses contain a minimal verified projection; legacy servers
// without this projection cannot safely supply verified presentation values.
export function verifiedIfcElement(mapping, indexedElement) {
  if (!mapping) return indexedElement;
  if (!mapping.ifc_verified_available) return { identity: indexedElement?.identity || { modelKey: mapping.model_key, globalId: mapping.ifc_global_id }, name: '', ifcType: '', description: null, objectType: null, tag: null };
  return { identity: indexedElement?.identity || { modelKey: mapping.model_key, globalId: mapping.ifc_global_id }, name: mapping.ifc_name, ifcType: mapping.ifc_type, description: mapping.ifc_description, objectType: mapping.ifc_object_type, tag: mapping.ifc_tag };
}
export function verifiedItemitAsset(mapping) {
  if (!mapping || !mapping.itemit_verified_available) return null;
  return { id: mapping.itemit_item_id, name: mapping.itemit_name, serial: mapping.itemit_serial, current_location: mapping.itemit_current_location, description: mapping.itemit_description, type: mapping.itemit_type, collections: mapping.itemit_collections || [] };
}
