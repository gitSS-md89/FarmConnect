import React, { useEffect, useState } from 'react';
import {
  View, Text, TextInput, Pressable, Modal, KeyboardAvoidingView, Platform, ScrollView, ActivityIndicator, Alert,
} from 'react-native';
import { useTheme } from '@/src/theme/ThemeContext';
import { api } from '@/src/lib/api';
import { symbol } from '@/src/lib/currency';
import { PrimaryButton } from '@/src/ui/components';

export type EditTarget =
  | { kind: 'produce'; item: any }
  | { kind: 'sale'; item: any }
  | { kind: 'invest'; item: any }
  | null;

/** Bottom sheet to restock/edit produce (FR-08), edit or void a sale (FR-11), or delete an expense. */
export function EditRecordModal({ target, onClose, onSaved }: { target: EditTarget; onClose: () => void; onSaved: () => Promise<void> | void }) {
  const { colors } = useTheme();
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const [restock, setRestock] = useState('');
  const [stock, setStock] = useState('');
  const [threshold, setThreshold] = useState('');
  const [name, setName] = useState('');
  const [qty, setQty] = useState('');
  const [rate, setRate] = useState('');
  const [notes, setNotes] = useState('');

  useEffect(() => {
    setErr(null); setRestock('');
    if (target?.kind === 'produce') {
      setName(target.item.name || '');
      setStock(String(target.item.quantity ?? ''));
      setThreshold(String(target.item.low_stock_threshold ?? ''));
    } else if (target?.kind === 'sale') {
      setQty(String(target.item.quantity ?? ''));
      setRate(String(target.item.rate ?? ''));
      setNotes(target.item.notes || '');
    }
  }, [target]);

  if (!target) return null;
  const it = target.item;

  const input = {
    backgroundColor: colors.surfaceSecondary, borderColor: colors.border, borderWidth: 1, borderRadius: 12,
    paddingHorizontal: 14, paddingVertical: 12, fontSize: 15, color: colors.onSurface,
  } as const;
  const Label = ({ children }: any) => (
    <Text style={{ color: colors.muted, fontSize: 13, fontWeight: '600', marginTop: 14, marginBottom: 6 }}>{children}</Text>
  );

  const run = async (fn: () => Promise<any>) => {
    setBusy(true); setErr(null);
    try { await fn(); await onSaved(); onClose(); }
    catch (e: any) { setErr(e.message); }
    finally { setBusy(false); }
  };

  const confirm = (title: string, msg: string, action: string, go: () => void) => {
    if (Platform.OS === 'web') {
      if (typeof window !== 'undefined' && window.confirm(`${title}\n\n${msg}`)) go();
      return;
    }
    Alert.alert(title, msg, [{ text: 'Cancel', style: 'cancel' }, { text: action, style: 'destructive', onPress: go }]);
  };

  const num = (v: string) => parseFloat(v.replace(',', '.'));

  const doRestock = () => {
    const n = num(restock);
    if (!(n > 0)) { setErr('Enter how much you are adding'); return; }
    run(() => api(`/produce/${it.produce_id}/restock`, { method: 'POST', body: JSON.stringify({ quantity: n }) }));
  };

  const saveProduce = () => {
    const payload: any = {};
    if (name.trim() && name.trim() !== it.name) payload.name = name.trim();
    const s = num(stock);
    if (stock !== '' && !(s >= 0)) { setErr('Stock must be 0 or more'); return; }
    if (stock !== '' && s !== Number(it.quantity)) payload.quantity = s;
    const t = num(threshold);
    if (threshold !== '' && t >= 0 && t !== Number(it.low_stock_threshold || 0)) payload.low_stock_threshold = t;
    if (!Object.keys(payload).length) { onClose(); return; }
    run(() => api(`/produce/${it.produce_id}`, { method: 'PATCH', body: JSON.stringify(payload) }));
  };

  const saveSale = () => {
    const payload: any = {};
    const q = num(qty), r = num(rate);
    if (!(q > 0) || !(r > 0)) { setErr('Quantity and rate must be more than 0'); return; }
    if (q !== Number(it.quantity)) payload.quantity = q;
    if (r !== Number(it.rate)) payload.rate = r;
    if (notes !== (it.notes || '')) payload.notes = notes;
    if (!Object.keys(payload).length) { onClose(); return; }
    run(() => api(`/sales/${it.sale_id}`, { method: 'PATCH', body: JSON.stringify(payload) }));
  };

  const voidSale = () => confirm('Void this sale?', `${it.quantity} ${it.produce_unit || ''} goes back into stock. The sale stays in your history marked as voided.`, 'Void sale',
    () => run(() => api(`/sales/${it.sale_id}/void`, { method: 'POST', body: JSON.stringify({}) })));

  const deleteInvest = () => confirm('Delete this expense?', 'This cannot be undone.', 'Delete',
    () => run(() => api(`/investments/${it.investment_id}`, { method: 'DELETE' })));

  const title = target.kind === 'produce' ? it.name : target.kind === 'sale' ? `${it.produce_name || 'Sale'} → ${it.seller_name || ''}` : it.category;

  return (
    <Modal visible transparent animationType="slide" onRequestClose={onClose}>
      <KeyboardAvoidingView behavior={Platform.OS === 'ios' ? 'padding' : undefined} style={{ flex: 1, justifyContent: 'flex-end', backgroundColor: 'rgba(0,0,0,0.4)' }}>
        <View style={{ backgroundColor: colors.surface, borderTopLeftRadius: 24, borderTopRightRadius: 24, padding: 24, maxHeight: '90%' }}>
          <View style={{ alignItems: 'center', marginBottom: 12 }}>
            <View style={{ width: 40, height: 4, backgroundColor: colors.border, borderRadius: 2 }} />
          </View>
          <Text style={{ color: colors.onSurface, fontSize: 22, fontWeight: '800' }}>{title}</Text>
          <ScrollView keyboardShouldPersistTaps="handled">
            {target.kind === 'produce' && (
              <>
                <Label>Add to stock (new harvest or purchase)</Label>
                <View style={{ flexDirection: 'row', gap: 8 }}>
                  <TextInput testID="restock-qty" style={[input, { flex: 1 }]} value={restock} onChangeText={setRestock}
                    keyboardType="decimal-pad" placeholder={`Quantity in ${it.unit}`} placeholderTextColor={colors.muted} />
                  <Pressable testID="restock-submit" onPress={doRestock} disabled={busy}
                    style={{ paddingHorizontal: 18, borderRadius: 12, justifyContent: 'center', backgroundColor: colors.brandPrimary }}>
                    <Text style={{ color: colors.onBrandPrimary, fontWeight: '700' }}>Add</Text>
                  </Pressable>
                </View>
                <Text style={{ color: colors.onSurface, fontWeight: '700', marginTop: 22 }}>Edit details</Text>
                <Label>Name</Label>
                <TextInput testID="edit-produce-name" style={input} value={name} onChangeText={setName} />
                <Label>{`Current stock (${it.unit}) — correct the count`}</Label>
                <TextInput testID="edit-produce-stock" style={input} value={stock} onChangeText={setStock} keyboardType="decimal-pad" />
                <Label>{`Low-stock alert at (${it.unit})`}</Label>
                <TextInput testID="edit-produce-threshold" style={input} value={threshold} onChangeText={setThreshold} keyboardType="decimal-pad" />
              </>
            )}

            {target.kind === 'sale' && (
              <>
                {it.voided ? (
                  <Text style={{ color: colors.error, marginTop: 12, fontWeight: '600' }}>This sale was voided.</Text>
                ) : (
                  <>
                    <Label>{`Quantity (${it.produce_unit || 'units'})`}</Label>
                    <TextInput testID="edit-sale-qty" style={input} value={qty} onChangeText={setQty} keyboardType="decimal-pad" />
                    <Label>{`Rate per ${it.produce_unit || 'unit'} (${symbol(it.currency)})`}</Label>
                    <TextInput testID="edit-sale-rate" style={input} value={rate} onChangeText={setRate} keyboardType="decimal-pad" />
                    <Label>Notes</Label>
                    <TextInput testID="edit-sale-notes" style={input} value={notes} onChangeText={setNotes} />
                    <Pressable testID="void-sale" onPress={voidSale} disabled={busy} style={{ marginTop: 18, alignSelf: 'flex-start' }}>
                      <Text style={{ color: colors.error, fontWeight: '700' }}>Void sale and return stock</Text>
                    </Pressable>
                  </>
                )}
              </>
            )}

            {target.kind === 'invest' && (
              <>
                <Text style={{ color: colors.muted, marginTop: 8 }}>{it.description || 'No description'}</Text>
                <Pressable testID="delete-invest" onPress={deleteInvest} disabled={busy} style={{ marginTop: 18, alignSelf: 'flex-start' }}>
                  <Text style={{ color: colors.error, fontWeight: '700' }}>Delete expense</Text>
                </Pressable>
              </>
            )}

            {err && <Text style={{ color: colors.error, marginTop: 12 }}>{err}</Text>}
          </ScrollView>

          <View style={{ flexDirection: 'row', gap: 12, marginTop: 20 }}>
            <Pressable testID="edit-cancel" onPress={onClose} style={{ flex: 1, paddingVertical: 14, borderRadius: 12, alignItems: 'center', borderWidth: 1, borderColor: colors.border }}>
              <Text style={{ color: colors.onSurface, fontWeight: '600' }}>Close</Text>
            </Pressable>
            {(target.kind === 'produce' || (target.kind === 'sale' && !it.voided)) && (
              <View style={{ flex: 1 }}>
                {busy ? <ActivityIndicator color={colors.brand} style={{ marginTop: 12 }} /> :
                  <PrimaryButton testID="edit-save" label="Save" onPress={target.kind === 'produce' ? saveProduce : saveSale} />}
              </View>
            )}
          </View>
        </View>
      </KeyboardAvoidingView>
    </Modal>
  );
}
